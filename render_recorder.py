import datetime as dt
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time
import wave
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np


IST = dt.timezone(dt.timedelta(hours=5, minutes=30), name="IST")
BASE = Path(os.getenv("RECORDER_BASE", "/tmp/tapo-recorder"))
PENDING = BASE / "pending"
LOGS = BASE / "logs"
TAPO_VIEW = Path(__file__).with_name("tapo_view.py")
FFMPEG = os.getenv("FFMPEG_BIN", "ffmpeg")
RCLONE = os.getenv("RCLONE_BIN", "rclone")
REMOTE_ROOT = os.getenv("REMOTE_ROOT", "gdrive:Tapo Camera/Recordings")
TAPO_DEVICE_ID = os.getenv("TAPO_DEVICE_ID", "").strip()

NO_MOTION_SECONDS = 60
MIN_RECORDING_SECONDS = 10
PRE_MOTION_SECONDS = 10
VIDEO_WIDTH, VIDEO_HEIGHT, VIDEO_FPS = 640, 360, 10
AUDIO_RATE, AUDIO_CHANNELS, AUDIO_SAMPLE_WIDTH = 16000, 1, 2
AUDIO_CHUNK_BYTES = AUDIO_RATE * AUDIO_CHANNELS * AUDIO_SAMPLE_WIDTH // 10
PIXEL_CHANGE_THRESHOLD = 25
MOTION_PERCENT_THRESHOLD = 1.2


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/healthz", "/"):
            self.send_error(404)
            return
        body = b"ok\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return


def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, name="health-server", daemon=True).start()
    log(f"Health endpoint listening on port {port}")
    return server


def log(message):
    line = f"[{dt.datetime.now(IST):%Y-%m-%d %H:%M:%S%z}] {message}"
    print(line, flush=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / "recorder.log").open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def log_rclone_errors(stderr):
    for line in stderr.splitlines():
        line = line.strip()
        if not line:
            continue
        if " ERROR :" in line:
            line = line.split(" ERROR :", 1)[1].strip()
        log(f"rclone error: {line}")


def prepare_secrets():
    session_secret = Path(os.getenv("TAPO_SESSION_SECRET_FILE", "/etc/secrets/tapo-session.json"))
    if not session_secret.is_file():
        raise RuntimeError(
            f"Missing {session_secret}; add your TapoView session as a Render secret file"
        )
    session_path = Path.home() / ".config" / "tapo-cli" / "session.json"
    session_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(session_secret, session_path)
    session_path.chmod(0o600)

    rclone_secret = Path(os.getenv("RCLONE_CONFIG_SECRET_FILE", "/etc/secrets/rclone.conf"))
    if not rclone_secret.is_file():
        raise RuntimeError(
            f"Missing {rclone_secret}; add your rclone configuration as a Render secret file"
        )
    BASE.mkdir(parents=True, exist_ok=True)
    writable_rclone_config = BASE / "rclone.conf"
    shutil.copyfile(rclone_secret, writable_rclone_config)
    writable_rclone_config.chmod(0o600)
    os.environ["RCLONE_CONFIG"] = str(writable_rclone_config)

    if not TAPO_DEVICE_ID:
        raise RuntimeError("Set TAPO_DEVICE_ID to the camera device ID")
    if not os.getenv("TAPO_EMAIL"):
        raise RuntimeError("Set TAPO_EMAIL to the Tapo account email")

    PENDING.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)


def read_exactly(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return data


def read_video_frame(process):
    frame_size = VIDEO_WIDTH * VIDEO_HEIGHT * 3
    data = bytearray()

    while len(data) < frame_size:
        chunk = process.stdout.read(
            frame_size - len(data)
        )

        if not chunk:
            return None

        data.extend(chunk)

    array = np.frombuffer(
        data,
        dtype=np.uint8,
    )

    return array.reshape(
        (VIDEO_HEIGHT, VIDEO_WIDTH, 3)
    )


def drain_log(stream, prefix):
    if stream is None:
        return
    try:
        for raw in iter(stream.readline, b""):
            message = raw.decode("utf-8", "replace").rstrip()
            if message:
                log(f"{prefix}: {message}")
    except (OSError, ValueError):
        pass


def read_audio_metadata(fd, relay_process, timeout=60):
    deadline = time.monotonic() + timeout
    content = bytearray()
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
        if not ready:
            if relay_process.poll() is not None:
                break
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        content.extend(chunk)
        if b"\n" in content:
            line = bytes(content).split(b"\n", 1)[0]
            try:
                metadata = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as error:
                raise RuntimeError(f"Invalid audio metadata from TapoView: {line!r}") from error
            if metadata.get("format") not in ("alaw", "mulaw"):
                raise RuntimeError(f"Unsupported Tapo microphone format: {metadata}")
            metadata["rate"] = int(metadata["rate"])
            metadata["channels"] = int(metadata["channels"])
            return metadata
    raise RuntimeError(
        "TapoView did not provide audio metadata; check its logs and confirm the session and camera microphone are available"
    )


def audio_worker(process, audio_buffer, audio_lock, stop_event):
    try:
        while not stop_event.is_set():
            block = read_exactly(process.stdout, AUDIO_CHUNK_BYTES)
            if block is None:
                break
            with audio_lock:
                audio_buffer.append((time.monotonic(), bytes(block)))
    except (OSError, ValueError):
        pass


def forward_relay_to_ffmpeg(relay, video_decoder, stop_event):
    try:
        while not stop_event.is_set():
            chunk = relay.stdout.read(65536)
            if not chunk:
                break
            video_decoder.stdin.write(chunk)
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        try:
            video_decoder.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass


class RelayPipeline:
    def __init__(self, relay, video_decoder, audio_decoder, stop_event, threads):
        self.relay = relay
        self.video_decoder = video_decoder
        self.audio_decoder = audio_decoder
        self.stop_event = stop_event
        self.threads = threads

    def stop(self):
        self.stop_event.set()
        for process in (self.relay, self.video_decoder, self.audio_decoder):
            if process is not None and process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        for process in (self.relay, self.video_decoder, self.audio_decoder):
            if process is None:
                continue
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            except OSError:
                pass
        for process in (self.relay, self.video_decoder, self.audio_decoder):
            if process is None:
                continue
            for name in ("stdin", "stdout", "stderr"):
                stream = getattr(process, name, None)
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        for thread in self.threads:
            if thread.is_alive():
                thread.join(timeout=2)


def start_relay_pipeline(audio_buffer, audio_lock):
    if os.name != "posix":
        raise RuntimeError("This Render deployment adapter expects Linux/POSIX file descriptors")

    audio_r, audio_w = os.pipe()
    info_r, info_w = os.pipe()
    stop_event = threading.Event()

    video_cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-fflags", "nobuffer", "-flags", "low_delay",
        "-probesize", "32768", "-analyzeduration", "0",
        "-i", "pipe:0",
        "-map", "0:v:0", "-an",
        "-vf", f"fps={VIDEO_FPS},scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}",
        "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
    ]
    video_decoder = subprocess.Popen(
        video_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )

    tapo_cmd = [
        sys.executable, str(TAPO_VIEW), "play", "--stdout",
        "--id", TAPO_DEVICE_ID,
        "--audio-fd", str(audio_w),
        "--audio-info-fd", str(info_w),
    ]
    try:
        relay = subprocess.Popen(
            tapo_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(audio_w, info_w),
            bufsize=0,
        )
    except Exception:
        os.close(audio_r)
        os.close(audio_w)
        os.close(info_r)
        os.close(info_w)
        video_decoder.terminate()
        video_decoder.wait(timeout=3)
        raise

    os.close(audio_w)
    os.close(info_w)
    log_threads = [
        threading.Thread(target=drain_log, args=(relay.stderr, "tapo-view"), daemon=True),
        threading.Thread(target=drain_log, args=(video_decoder.stderr, "ffmpeg-video"), daemon=True),
    ]
    for thread in log_threads:
        thread.start()

    feeder = threading.Thread(
        target=forward_relay_to_ffmpeg,
        args=(relay, video_decoder, stop_event),
        name="relay-video-feeder",
        daemon=True,
    )
    feeder.start()

    try:
        metadata = read_audio_metadata(info_r, relay)
    except Exception:
        partial = RelayPipeline(
            relay, video_decoder, None, stop_event, [feeder, *log_threads]
        )
        partial.stop()
        raise
    finally:
        os.close(info_r)

    log(
        f"Tapo microphone: {metadata['format']} at {metadata['rate']} Hz, "
        f"{metadata['channels']} channel(s)"
    )
    audio_cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-f", metadata["format"], "-ar", str(metadata["rate"]),
        "-ac", str(metadata["channels"]), "-i", "pipe:0",
        "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS), "pipe:1",
    ]
    try:
        audio_decoder = subprocess.Popen(
            audio_cmd,
            stdin=audio_r,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
    except Exception:
        partial = RelayPipeline(
            relay, video_decoder, None, stop_event, [feeder, *log_threads]
        )
        partial.stop()
        raise
    finally:
        os.close(audio_r)

    audio_stop = threading.Event()
    audio_thread = threading.Thread(
        target=audio_worker,
        args=(audio_decoder, audio_buffer, audio_lock, audio_stop),
        name="audio-buffer-reader",
        daemon=True,
    )
    audio_thread.start()
    audio_log_thread = threading.Thread(
        target=drain_log, args=(audio_decoder.stderr, "ffmpeg-audio"), daemon=True
    )
    audio_log_thread.start()

    return RelayPipeline(
        relay, video_decoder, audio_decoder, stop_event,
        [feeder, audio_thread, audio_log_thread, *log_threads],
    )


def create_filename(start_time):
    folder = start_time.strftime("%d-%m-%y")
    filename = start_time.strftime("%I-%M %p - %d-%m-%y") + ".mp4"
    return folder, filename


def should_finalize_recording(now_mono, last_motion_mono, recording_start_mono):
    return (
        now_mono - last_motion_mono >= NO_MOTION_SECONDS
        and now_mono - recording_start_mono >= MIN_RECORDING_SECONDS
    )


def write_wav(path, chunks):
    with wave.open(str(path), "wb") as audio_file:
        audio_file.setnchannels(AUDIO_CHANNELS)
        audio_file.setsampwidth(AUDIO_SAMPLE_WIDTH)
        audio_file.setframerate(AUDIO_RATE)
        for _, data in chunks:
            audio_file.writeframes(data)


def mux_audio_video(video_file, audio_file, final_file):
    if not audio_file.exists() or audio_file.stat().st_size == 0:
        log("No audio file found; keeping video-only recording")
        return video_file
    command = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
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
    video_file.unlink(missing_ok=True)
    audio_file.unlink(missing_ok=True)
    return final_file


def upload_file(local_file, remote_folder):
    command = [
        RCLONE, "--log-level", "ERROR", "copy", str(local_file), remote_folder,
        "--retries", "5", "--low-level-retries", "10",
        "--timeout", "60s", "--contimeout", "15s",
    ]
    log(f"Uploading: {local_file.name}")
    result = subprocess.run(command, capture_output=True, text=True)
    if result.stderr.strip():
        log_rclone_errors(result.stderr)
    if result.returncode == 0:
        log(f"Upload successful: {local_file.name}")
        return True
    log(f"Upload failed; keeping local file: {local_file.name}")
    return False


def cleanup_old_recordings():
    command = [RCLONE, "--log-level", "ERROR", "lsjson", REMOTE_ROOT, "--recursive", "--files-only"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        log("Could not list remote recordings for retention cleanup")
        log_rclone_errors(result.stderr)
        return
    try:
        items = json.loads(result.stdout)
    except json.JSONDecodeError:
        return
    files = [item for item in items if item.get("Path", "").lower().endswith(".mp4")]
    total = sum(int(item.get("Size", 0)) for item in files)
    limit = int(7.8 * 1024 * 1024 * 1024)
    if total <= limit:
        return
    files.sort(key=lambda item: item.get("ModTime", ""))
    for item in files:
        if total <= limit:
            break
        relative_path = item.get("Path", "")
        size = int(item.get("Size", 0))
        remote_file = f"{REMOTE_ROOT}/{relative_path}"
        deleted = subprocess.run(
            [RCLONE, "--log-level", "ERROR", "deletefile", remote_file],
            capture_output=True,
            text=True,
        )
        if deleted.returncode == 0:
            total -= size
            log(f"Deleted oldest recording: {relative_path}")
        else:
            log(f"Failed to delete oldest recording: {relative_path}")
            log_rclone_errors(deleted.stderr)


def start_video_writer(output_file):
    writer = cv2.VideoWriter(
        str(output_file), cv2.VideoWriter_fourcc(*"mp4v"), VIDEO_FPS,
        (VIDEO_WIDTH, VIDEO_HEIGHT),
    )
    if not writer.isOpened():
        raise RuntimeError("Could not create the temporary video file")
    return writer


def run_recorder():
    audio_buffer = deque(maxlen=PRE_MOTION_SECONDS * 10 + 5)
    audio_lock = threading.Lock()
    log("Starting Tapo cloud-relay motion recorder")
    log(f"Keeping a {PRE_MOTION_SECONDS}-second video and audio buffer")

    pipeline = start_relay_pipeline(audio_buffer, audio_lock)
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
                pipeline = start_relay_pipeline(audio_buffer, audio_lock)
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
                _, threshold = cv2.threshold(
                    difference, PIXEL_CHANGE_THRESHOLD, 255, cv2.THRESH_BINARY
                )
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
                    remote_folder = f"{REMOTE_ROOT}/{folder}"
                    writer = start_video_writer(output_video)
                    for frame_time, buffered_frame in frame_buffer:
                        if (now - frame_time).total_seconds() <= PRE_MOTION_SECONDS:
                            writer.write(buffered_frame)
                    with audio_lock:
                        recorded_audio = [
                            (stamp, data)
                            for stamp, data in audio_buffer
                            if mono - stamp <= PRE_MOTION_SECONDS
                        ]
                    log(f"Motion detected; recording with buffered audio: {filename}")

            if writer is not None:
                writer.write(frame)
                with audio_lock:
                    last_audio_time = recorded_audio[-1][0] if recorded_audio else mono
                    new_audio = [
                        (stamp, data) for stamp, data in audio_buffer if stamp > last_audio_time
                    ]
                recorded_audio.extend(new_audio)
                quiet_time = mono - last_motion_mono
                record_time = mono - recording_start_mono

                if should_finalize_recording(mono, last_motion_mono, recording_start_mono):
                    log(f"No motion for {NO_MOTION_SECONDS} seconds; finalizing recording")
                    writer.release()
                    writer = None
                    write_wav(audio_file, recorded_audio)
                    completed_file = mux_audio_video(output_video, audio_file, final_file)
                    if completed_file.exists() and completed_file.stat().st_size > 0:
                        if upload_file(completed_file, remote_folder):
                            cleanup_failed = False
                            for temp_file in (output_video, audio_file, final_file):
                                try:
                                    if temp_file is not None:
                                        temp_file.unlink(missing_ok=True)
                                except OSError as error:
                                    cleanup_failed = True
                                    log(f"Failed to delete temporary recording file {temp_file.name}: {error}")
                            if not cleanup_failed:
                                log("Temporary recording files deleted after successful upload")
                            cleanup_old_recordings()
                    else:
                        log(f"Recording output missing or empty; not uploading: {filename}")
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
    start_health_server()
    prepare_secrets()
    try:
        run_recorder()
    except KeyboardInterrupt:
        log("Recorder stopped by user")
    except Exception as error:
        log(f"Fatal error: {error}")
        raise


if __name__ == "__main__":
    main()
