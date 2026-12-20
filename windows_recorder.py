import configparser
import datetime as dt
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import wave
from collections import deque
from pathlib import Path

import cv2
import numpy as np


IST = dt.timezone(dt.timedelta(hours=5, minutes=30), name="IST")
BASE = Path(os.getenv("RECORDER_BASE", str(Path.home() / "TapoMotionRecorder")))
CONFIG = Path(os.getenv("RECORDER_CONFIG", str(Path(__file__).with_name("config.ini"))))
PENDING = BASE / "pending"
LOGS = BASE / "logs"
TAPO_VIEW = Path(__file__).with_name("tapo_view.py")

NO_MOTION_SECONDS = 60
MIN_RECORDING_SECONDS = 10
PRE_MOTION_SECONDS = 10
VIDEO_WIDTH, VIDEO_HEIGHT, VIDEO_FPS = 640, 360, 10
AUDIO_RATE, AUDIO_CHANNELS, AUDIO_SAMPLE_WIDTH = 16000, 1, 2
AUDIO_CHUNK_BYTES = AUDIO_RATE * AUDIO_CHANNELS * AUDIO_SAMPLE_WIDTH // 10
PIXEL_CHANGE_THRESHOLD = 25
MOTION_PERCENT_THRESHOLD = 1.2
MAX_REMOTE_BYTES = int(7.8 * 1024 * 1024 * 1024)


class Settings:
    def __init__(self):
        parser = configparser.ConfigParser(interpolation=None)
        if CONFIG.is_file():
            parser.read(CONFIG, encoding="utf-8")
        self.email = os.getenv("TAPO_EMAIL", parser.get("Tapo", "email", fallback="").strip())
        self.device_id = os.getenv("TAPO_DEVICE_ID", parser.get("Tapo", "device_id", fallback="").strip())
        self.remote_root = os.getenv(
            "REMOTE_ROOT", parser.get("Storage", "remote_root", fallback="gdrive:Tapo Motion Recordings").strip()
        )
        self.ffmpeg = os.getenv("FFMPEG_BIN", parser.get("Tools", "ffmpeg", fallback="ffmpeg").strip())
        self.rclone = os.getenv("RCLONE_BIN", parser.get("Tools", "rclone", fallback="rclone").strip())
        rclone_config = os.getenv("RCLONE_CONFIG", parser.get("Storage", "rclone_config", fallback="").strip())
        if rclone_config:
            os.environ["RCLONE_CONFIG"] = str(Path(rclone_config).expanduser())
        if not self.email:
            raise RuntimeError(f"Set TAPO_EMAIL or [Tapo] email in {CONFIG}")
        if not self.device_id:
            raise RuntimeError(f"Set TAPO_DEVICE_ID or [Tapo] device_id in {CONFIG}")
        if not TAPO_VIEW.is_file():
            raise RuntimeError(f"Missing TapoView script: {TAPO_VIEW}")
        if not (Path.home() / ".config" / "tapo-cli" / "session.json").is_file():
            raise RuntimeError(
                "TapoView session was not found. Run tapo_view.py list from CMD and finish Tapo login first."
            )
        os.environ["TAPO_EMAIL"] = self.email
        self.ffmpeg = self._resolve_executable(self.ffmpeg, "FFMPEG_BIN")
        self.rclone = self._resolve_executable(self.rclone, "RCLONE_BIN")

    @staticmethod
    def _resolve_executable(value, variable):
        candidate = Path(value).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        located = shutil.which(value)
        if located:
            return located
        raise RuntimeError(f"Could not find {variable} executable {value!r}; install it or add it to PATH")


def log(message):
    line = f"[{dt.datetime.now(IST):%Y-%m-%d %H:%M:%S%z}] {message}"
    print(line, flush=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / "recorder.log").open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def log_subprocess(stream, prefix):
    if stream is None:
        return
    try:
        for raw in iter(stream.readline, b""):
            text = raw.decode("utf-8", "replace").strip()
            if text:
                log(f"{prefix}: {text}")
    except (OSError, ValueError):
        pass


def read_exactly(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


def read_socket_exactly(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("TapoView closed the audio channel during metadata")
        data.extend(chunk)
    return bytes(data)


def read_video_frame(process):
    frame_size = VIDEO_WIDTH * VIDEO_HEIGHT * 3
    data = read_exactly(process.stdout, frame_size)
    if data is None:
        return None
    array = np.frombuffer(data, dtype=np.uint8)
    return array.reshape((VIDEO_HEIGHT, VIDEO_WIDTH, 3))


def write_wav(path, chunks):
    with wave.open(str(path), "wb") as audio_file:
        audio_file.setnchannels(AUDIO_CHANNELS)
        audio_file.setsampwidth(AUDIO_SAMPLE_WIDTH)
        audio_file.setframerate(AUDIO_RATE)
        for _, data in chunks:
            audio_file.writeframes(data)


def start_video_decoder(settings):
    command = [
        settings.ffmpeg, "-hide_banner", "-loglevel", "error",
        "-fflags", "nobuffer", "-flags", "low_delay",
        "-probesize", "32768", "-analyzeduration", "0",
        "-i", "pipe:0", "-map", "0:v:0", "-an",
        "-vf", f"fps={VIDEO_FPS},scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}",
        "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
    ]
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=0)


def forward_video(relay, decoder):
    try:
        while True:
            chunk = relay.stdout.read(65536)
            if not chunk:
                break
            decoder.stdin.write(chunk)
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        try:
            decoder.stdin.close()
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            pass


def forward_audio(audio_socket, decoder, stop_event):
    try:
        while not stop_event.is_set():
            chunk = audio_socket.recv(65536)
            if not chunk:
                break
            decoder.stdin.write(chunk)
            decoder.stdin.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        try:
            decoder.stdin.close()
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            pass


def audio_worker(process, audio_buffer, audio_lock, stop_event):
    try:
        while not stop_event.is_set():
            block = read_exactly(process.stdout, AUDIO_CHUNK_BYTES)
            if block is None:
                break
            with audio_lock:
                audio_buffer.append((time.monotonic(), block))
    except (OSError, ValueError):
        pass


def stop_process(process):
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    except OSError:
        pass


def close_process_pipes(process):
    if process is None:
        return
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(process, name, None)
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


class RelayPipeline:
    def __init__(self, relay, video_decoder, audio_decoder, audio_socket, stop_event, threads):
        self.relay = relay
        self.video_decoder = video_decoder
        self.audio_decoder = audio_decoder
        self.audio_socket = audio_socket
        self.stop_event = stop_event
        self.threads = threads

    def stop(self):
        self.stop_event.set()
        if self.audio_socket is not None:
            try:
                self.audio_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.audio_socket.close()
            except OSError:
                pass
        for process in (self.relay, self.video_decoder, self.audio_decoder):
            stop_process(process)
        for process in (self.relay, self.video_decoder, self.audio_decoder):
            close_process_pipes(process)
        for thread in self.threads:
            if thread.is_alive():
                thread.join(timeout=2)


def start_relay_pipeline(settings, audio_buffer, audio_lock):
    audio_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    audio_server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    audio_server.bind(("127.0.0.1", 0))
    audio_server.listen(1)
    audio_server.settimeout(60)
    audio_port = audio_server.getsockname()[1]
    video_decoder = None
    audio_decoder = None
    relay = None
    audio_socket = None
    threads = []
    stop_event = threading.Event()
    try:
        video_decoder = start_video_decoder(settings)
        tapo_command = [
            sys.executable, str(TAPO_VIEW), "play", "--stdout", "--id", settings.device_id,
            "--audio-socket-port", str(audio_port),
        ]
        relay = subprocess.Popen(tapo_command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, bufsize=0, env=os.environ.copy())
        relay_log = threading.Thread(target=log_subprocess, args=(relay.stderr, "tapo-view"), daemon=True)
        video_log = threading.Thread(target=log_subprocess, args=(video_decoder.stderr, "ffmpeg-video"), daemon=True)
        threads.extend((relay_log, video_log))
        relay_log.start()
        video_log.start()
        video_feeder = threading.Thread(target=forward_video, args=(relay, video_decoder),
                                        name="tapo-video-feeder", daemon=True)
        threads.append(video_feeder)
        video_feeder.start()

        audio_socket, _ = audio_server.accept()
        audio_socket.settimeout(60)
        header_size = struct.unpack("!I", read_socket_exactly(audio_socket, 4))[0]
        if header_size <= 0 or header_size > 4096:
            raise RuntimeError(f"Invalid Tapo audio metadata size: {header_size}")
        metadata = json.loads(read_socket_exactly(audio_socket, header_size).decode("utf-8"))
        audio_socket.settimeout(None)
        if metadata.get("format") not in ("alaw", "mulaw"):
            raise RuntimeError(f"Unsupported Tapo microphone format: {metadata}")
        rate, channels = int(metadata["rate"]), int(metadata["channels"])
        log(f"Tapo microphone: {metadata['format']} at {rate} Hz, {channels} channel(s)")

        audio_command = [
            settings.ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", metadata["format"], "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
            "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS), "pipe:1",
        ]
        audio_decoder = subprocess.Popen(audio_command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, bufsize=0)
        audio_log = threading.Thread(target=log_subprocess, args=(audio_decoder.stderr, "ffmpeg-audio"), daemon=True)
        audio_feeder = threading.Thread(target=forward_audio, args=(audio_socket, audio_decoder, stop_event),
                                        name="tapo-audio-feeder", daemon=True)
        audio_reader = threading.Thread(target=audio_worker,
                                        args=(audio_decoder, audio_buffer, audio_lock, stop_event),
                                        name="audio-buffer-reader", daemon=True)
        threads.extend((audio_log, audio_feeder, audio_reader))
        audio_log.start()
        audio_feeder.start()
        audio_reader.start()
        return RelayPipeline(relay, video_decoder, audio_decoder, audio_socket, stop_event, threads)
    except Exception:
        stop_event.set()
        if audio_socket is not None:
            try:
                audio_socket.close()
            except OSError:
                pass
        for process in (relay, video_decoder, audio_decoder):
            stop_process(process)
            close_process_pipes(process)
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=1)
        raise
    finally:
        audio_server.close()


def create_filename(start_time):
    folder = start_time.strftime("%d-%m-%y")
    filename = start_time.strftime("%I-%M %p - %d-%m-%y") + ".mp4"
    return folder, filename


def should_finalize_recording(now_mono, last_motion_mono, recording_start_mono):
    return (
        now_mono - last_motion_mono >= NO_MOTION_SECONDS
        and now_mono - recording_start_mono >= MIN_RECORDING_SECONDS
    )


def mux_audio_video(settings, video_file, audio_file, final_file):
    if not audio_file.exists() or audio_file.stat().st_size == 0:
        log("No audio file found; keeping video-only recording")
        return video_file
    command = [
        settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(video_file), "-i", str(audio_file),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart",
        str(final_file),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 or not final_file.exists():
        log(f"Audio/video merge failed; keeping video-only file: {result.stderr[-500:]}")
        return video_file
    return final_file


def upload_file(settings, local_file, remote_folder):
    command = [
        settings.rclone, "--log-level", "ERROR", "copy", str(local_file), remote_folder,
        "--retries", "5", "--low-level-retries", "10", "--timeout", "60s", "--contimeout", "15s",
    ]
    log(f"Uploading: {local_file.name}")
    result = subprocess.run(command, capture_output=True, text=True, env=os.environ.copy())
    for line in result.stderr.splitlines():
        if line.strip():
            log(f"rclone: {line.strip()}")
    if result.returncode == 0:
        log(f"Upload successful: {local_file.name}")
        return True
    log(f"Upload failed; keeping local file: {local_file.name}")
    return False


def cleanup_uploaded_files(files):
    cleanup_failed = False
    for file in files:
        try:
            file.unlink(missing_ok=True)
        except OSError as error:
            cleanup_failed = True
            log(f"Failed to delete temporary recording file {file.name}: {error}")
    if not cleanup_failed:
        log("Temporary recording files deleted after successful upload")


def cleanup_old_recordings(settings):
    command = [settings.rclone, "--log-level", "ERROR", "lsjson", settings.remote_root,
               "--recursive", "--files-only"]
    result = subprocess.run(command, capture_output=True, text=True, env=os.environ.copy())
    if result.returncode != 0:
        log("Could not list remote recordings for retention cleanup")
        return
    try:
        items = json.loads(result.stdout)
    except json.JSONDecodeError:
        return
    files = [item for item in items if item.get("Path", "").lower().endswith(".mp4")]
    total = sum(int(item.get("Size", 0)) for item in files)
    if total <= MAX_REMOTE_BYTES:
        return
    files.sort(key=lambda item: item.get("ModTime", ""))
    for item in files:
        if total <= MAX_REMOTE_BYTES:
            break
        relative = item.get("Path", "")
        size = int(item.get("Size", 0))
        remote_file = f"{settings.remote_root}/{relative}"
        deleted = subprocess.run([settings.rclone, "--log-level", "ERROR", "deletefile", remote_file],
                                 capture_output=True, text=True, env=os.environ.copy())
        if deleted.returncode == 0:
            total -= size
            log(f"Deleted oldest recording: {relative}")
        elif deleted.stderr.strip():
            log(f"rclone error: {deleted.stderr.strip()}")


def start_video_writer(output_file):
    writer = cv2.VideoWriter(str(output_file), cv2.VideoWriter_fourcc(*"mp4v"),
                             VIDEO_FPS, (VIDEO_WIDTH, VIDEO_HEIGHT))
    if not writer.isOpened():
        raise RuntimeError("Could not create the temporary video file")
    return writer


def run_recorder(settings):
    audio_buffer = deque(maxlen=PRE_MOTION_SECONDS * 10 + 5)
    audio_lock = threading.Lock()
    log("Starting Tapo cloud-relay motion recorder for Windows")
    log(f"Keeping a {PRE_MOTION_SECONDS}-second video and audio buffer")

    while True:
        try:
            pipeline = start_relay_pipeline(settings, audio_buffer, audio_lock)
            break
        except Exception as error:
            log(f"Could not start Tapo relay pipeline: {error}; retrying in 10 seconds")
            time.sleep(10)

    previous_gray = None
    frame_buffer = deque(maxlen=PRE_MOTION_SECONDS * VIDEO_FPS)
    writer = None
    recording_start_mono = last_motion_mono = None
    output_video = audio_file = final_file = remote_folder = None
    recorded_audio = []

    try:
        while True:
            frame = read_video_frame(pipeline.video_decoder)
            if frame is None:
                log("Tapo relay/video decoder ended; restarting stream")
                pipeline.stop()
                with audio_lock:
                    audio_buffer.clear()
                frame_buffer.clear()
                previous_gray = None
                time.sleep(3)
                while True:
                    try:
                        pipeline = start_relay_pipeline(settings, audio_buffer, audio_lock)
                        break
                    except Exception as error:
                        log(f"Could not restart Tapo relay pipeline: {error}; retrying in 10 seconds")
                        time.sleep(10)
                continue

            now = dt.datetime.now(IST)
            mono = time.monotonic()
            frame_buffer.append((now, frame.copy()))
            small = cv2.resize(frame, (320, 180))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            gray = cv2.GaussianBlur(gray, (21, 21), 0)
            motion = False
            if previous_gray is not None:
                difference = cv2.absdiff(previous_gray, gray)
                _, threshold = cv2.threshold(difference, PIXEL_CHANGE_THRESHOLD, 255, cv2.THRESH_BINARY)
                changed_percent = cv2.countNonZero(threshold) * 100 / threshold.size
                motion = changed_percent >= MOTION_PERCENT_THRESHOLD
            previous_gray = gray

            if motion:
                last_motion_mono = mono
                if writer is None:
                    recording_start_mono = mono
                    folder, filename = create_filename(now)
                    output_video = PENDING / (filename + ".video.mp4")
                    audio_file = PENDING / (filename + ".audio.wav")
                    final_file = PENDING / filename
                    remote_folder = f"{settings.remote_root}/{folder}"
                    writer = start_video_writer(output_video)
                    for frame_time, buffered_frame in frame_buffer:
                        if (now - frame_time).total_seconds() <= PRE_MOTION_SECONDS:
                            writer.write(buffered_frame)
                    with audio_lock:
                        recorded_audio = [(stamp, data) for stamp, data in audio_buffer
                                          if mono - stamp <= PRE_MOTION_SECONDS]
                    log(f"Motion detected; recording with buffered audio: {filename}")

            if writer is not None:
                writer.write(frame)
                with audio_lock:
                    last_audio_time = recorded_audio[-1][0] if recorded_audio else mono
                    new_audio = [(stamp, data) for stamp, data in audio_buffer if stamp > last_audio_time]
                recorded_audio.extend(new_audio)

                if should_finalize_recording(mono, last_motion_mono, recording_start_mono):
                    log(f"No motion for {NO_MOTION_SECONDS} seconds; finalizing recording")
                    writer.release()
                    writer = None
                    write_wav(audio_file, recorded_audio)
                    completed_file = mux_audio_video(settings, output_video, audio_file, final_file)
                    if completed_file.exists() and completed_file.stat().st_size > 0:
                        if upload_file(settings, completed_file, remote_folder):
                            cleanup_uploaded_files((output_video, audio_file, final_file))
                            cleanup_old_recordings(settings)
                    else:
                        log(f"Recording output missing or empty; not uploading: {final_file.name}")
                    recording_start_mono = last_motion_mono = None
                    output_video = audio_file = final_file = remote_folder = None
                    recorded_audio = []
                    frame_buffer.clear()
            time.sleep(0.01)
    finally:
        if writer is not None:
            writer.release()
        pipeline.stop()


def main():
    BASE.mkdir(parents=True, exist_ok=True)
    PENDING.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    try:
        settings = Settings()
        run_recorder(settings)
    except KeyboardInterrupt:
        log("Recorder stopped by user")
    except Exception as error:
        log(f"Fatal error: {error}")
        raise


if __name__ == "__main__":
    main()
