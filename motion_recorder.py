import configparser
import datetime as dt
import json
import subprocess
import threading
import time
import wave
from collections import deque
from pathlib import Path

import cv2
import numpy as np


BASE = Path(r"C:\TapoRecorder")
CONFIG = BASE / "config.ini"
PENDING = BASE / "pending"
LOGS = BASE / "logs"

FFMPEG = Path(r"C:\ffmpeg\bin\ffmpeg.exe")
RCLONE = (
    Path.home()
    / "Downloads"
    / "rclone-v1.76.1-windows-amd64"
    / "rclone-v1.76.1-windows-amd64"
    / "rclone.exe"
)

REMOTE_ROOT = "gdrive:Tapo Camera/Recordings"

NO_MOTION_SECONDS = 60
MIN_RECORDING_SECONDS = 10
PRE_MOTION_SECONDS = 10

VIDEO_WIDTH = 640
VIDEO_HEIGHT = 360
VIDEO_FPS = 10

AUDIO_RATE = 16000
AUDIO_CHANNELS = 1
AUDIO_SAMPLE_WIDTH = 2
AUDIO_CHUNK_BYTES = AUDIO_RATE * AUDIO_CHANNELS * AUDIO_SAMPLE_WIDTH // 10

PIXEL_CHANGE_THRESHOLD = 25
MOTION_PERCENT_THRESHOLD = 1.2


def log(message):
    line = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {message}"
    print(line, flush=True)

    LOGS.mkdir(parents=True, exist_ok=True)

    with (LOGS / "recorder.log").open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def load_rtsp_url():
    config = configparser.ConfigParser()
    config.read(CONFIG, encoding="utf-8")

    url = config.get("Camera", "rtsp_url", fallback="").strip()

    if not url or "PASTE_YOUR" in url:
        raise RuntimeError(
            "Add your RTSP URL to C:\\TapoRecorder\\config.ini"
        )

    return url


def start_video_stream(url):
    command = [
        str(FFMPEG),
        "-hide_banner",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-fflags",
        "nobuffer",
        "-flags",
        "low_delay",
        "-analyzeduration",
        "1000000",
        "-probesize",
        "1000000",
        "-i",
        url,
        "-an",
        "-vf",
        f"fps={VIDEO_FPS},scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}",
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]

    return subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        bufsize=0,
    )


def start_audio_stream(url):
    command = [
        str(FFMPEG),
        "-hide_banner",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-fflags",
        "nobuffer",
        "-flags",
        "low_delay",
        "-analyzeduration",
        "1000000",
        "-probesize",
        "1000000",
        "-i",
        url,
        "-map",
        "0:a:0",
        "-vn",
        "-f",
        "s16le",
        "-ar",
        str(AUDIO_RATE),
        "-ac",
        str(AUDIO_CHANNELS),
        "pipe:1",
    ]

    return subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        bufsize=0,
    )


def stop_process(process):
    if process is None:
        return

    try:
        if process.poll() is None:
            process.kill()

        process.wait(timeout=5)

    except Exception:
        pass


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


def audio_reader(process, audio_buffer, audio_lock, stop_event):
    while not stop_event.is_set():
        data = process.stdout.read(AUDIO_CHUNK_BYTES)

        if not data:
            break

        with audio_lock:
            audio_buffer.append(
                (time.monotonic(), bytes(data))
            )


def create_filename(start_time):
    folder = start_time.strftime("%d-%m-%y")
    filename = start_time.strftime(
        "%I-%M %p - %d-%m-%y"
    ) + ".mp4"

    return folder, filename


def write_wav(filename, chunks):
    with wave.open(str(filename), "wb") as audio:
        audio.setnchannels(AUDIO_CHANNELS)
        audio.setsampwidth(AUDIO_SAMPLE_WIDTH)
        audio.setframerate(AUDIO_RATE)

        for _, data in chunks:
            audio.writeframes(data)


def merge_audio_video(video_file, audio_file, final_file):
    if (
        not audio_file.exists()
        or audio_file.stat().st_size == 0
    ):
        log("No audio found; keeping video-only file")
        return video_file

    command = [
        str(FFMPEG),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video_file),
        "-i",
        str(audio_file),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(final_file),
    ]

    result = subprocess.run(command)

    if (
        result.returncode != 0
        or not final_file.exists()
    ):
        log("Audio/video merge failed; using video-only")
        return video_file

    video_file.unlink(missing_ok=True)
    audio_file.unlink(missing_ok=True)

    return final_file


def upload_file(local_file, remote_folder):
    command = [
        str(RCLONE),
        "copy",
        str(local_file),
        remote_folder,
        "--retries",
        "5",
        "--low-level-retries",
        "10",
        "--timeout",
        "60s",
        "--contimeout",
        "15s",
    ]

    log(f"Uploading: {local_file.name}")

    result = subprocess.run(command)

    if result.returncode == 0:
        log(f"Upload successful: {local_file.name}")
        local_file.unlink(missing_ok=True)
        return True

    log(f"Upload failed; keeping local file: {local_file.name}")
    return False


def cleanup_old_recordings():
    result = subprocess.run(
        [
            str(RCLONE),
            "lsjson",
            REMOTE_ROOT,
            "--recursive",
            "--files-only",
        ],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        return

    try:
        files = [
            item
            for item in json.loads(result.stdout)
            if item.get("Path", "")
            .lower()
            .endswith(".mp4")
        ]

    except Exception:
        return

    total_size = sum(
        int(item.get("Size", 0))
        for item in files
    )

    limit = int(7.8 * 1024 * 1024 * 1024)

    files.sort(
        key=lambda item: item.get("ModTime", "")
    )

    for item in files:
        if total_size <= limit:
            break

        size = int(item.get("Size", 0))
        remote_file = (
            f"{REMOTE_ROOT}/{item['Path']}"
        )

        deleted = subprocess.run(
            [
                str(RCLONE),
                "deletefile",
                remote_file,
            ]
        ).returncode == 0

        if deleted:
            total_size -= size
            log(
                f"Deleted oldest recording: "
                f"{item['Path']}"
            )


def run_recorder():
    url = load_rtsp_url()

    log("Starting video and audio recorder")
    log(
        f"Keeping a {PRE_MOTION_SECONDS}-second "
        "video and audio buffer"
    )

    video_process = start_video_stream(url)
    audio_process = start_audio_stream(url)

    audio_buffer = deque(
        maxlen=PRE_MOTION_SECONDS * 10 + 5
    )

    audio_lock = threading.Lock()
    stop_audio = threading.Event()

    audio_thread = threading.Thread(
        target=audio_reader,
        args=(
            audio_process,
            audio_buffer,
            audio_lock,
            stop_audio,
        ),
        daemon=True,
    )

    audio_thread.start()

    previous_gray = None

    video_buffer = deque(
        maxlen=PRE_MOTION_SECONDS * VIDEO_FPS
    )

    writer = None
    recording_start = None
    last_motion = None

    video_file = None
    audio_file = None
    final_file = None
    remote_folder = None

    recorded_audio = []

    try:
        while True:
            frame = read_video_frame(video_process)

            if frame is None:
                log("Video stream ended; reconnecting")

                stop_process(video_process)
                time.sleep(3)

                video_process = start_video_stream(url)
                previous_gray = None
                video_buffer.clear()

                continue

            now = dt.datetime.now()
            monotonic_now = time.monotonic()

            video_buffer.append(
                (now, frame.copy())
            )

            small_frame = cv2.resize(
                frame,
                (320, 180),
            )

            gray = cv2.cvtColor(
                small_frame,
                cv2.COLOR_BGR2GRAY,
            )

            gray = cv2.GaussianBlur(
                gray,
                (21, 21),
                0,
            )

            motion = False

            if previous_gray is not None:
                difference = cv2.absdiff(
                    previous_gray,
                    gray,
                )

                _, threshold = cv2.threshold(
                    difference,
                    PIXEL_CHANGE_THRESHOLD,
                    255,
                    cv2.THRESH_BINARY,
                )

                changed_percent = (
                    cv2.countNonZero(threshold)
                    * 100
                    / threshold.size
                )

                motion = (
                    changed_percent
                    >= MOTION_PERCENT_THRESHOLD
                )

            previous_gray = gray

            if motion:
                last_motion = now

                if writer is None:
                    recording_start = now

                    folder, filename = create_filename(
                        now
                    )

                    video_file = (
                        PENDING
                        / (filename + ".video.mp4")
                    )

                    audio_file = (
                        PENDING
                        / (filename + ".wav")
                    )

                    final_file = PENDING / filename

                    remote_folder = (
                        f"{REMOTE_ROOT}/{folder}"
                    )

                    writer = cv2.VideoWriter(
                        str(video_file),
                        cv2.VideoWriter_fourcc(*"mp4v"),
                        VIDEO_FPS,
                        (VIDEO_WIDTH, VIDEO_HEIGHT),
                    )

                    if not writer.isOpened():
                        raise RuntimeError(
                            "Could not create video file"
                        )

                    for frame_time, buffered_frame in video_buffer:
                        age = (
                            now - frame_time
                        ).total_seconds()

                        if age <= PRE_MOTION_SECONDS:
                            writer.write(
                                buffered_frame
                            )

                    with audio_lock:
                        recorded_audio = [
                            (timestamp, data)
                            for timestamp, data in audio_buffer
                            if monotonic_now - timestamp
                            <= PRE_MOTION_SECONDS
                        ]

                    log(
                        "Motion detected; recording with "
                        f"buffered audio: {filename}"
                    )

            if writer is not None:
                writer.write(frame)

                with audio_lock:
                    last_audio_time = (
                        recorded_audio[-1][0]
                        if recorded_audio
                        else 0
                    )

                    new_audio = [
                        (timestamp, data)
                        for timestamp, data in audio_buffer
                        if timestamp > last_audio_time
                    ]

                recorded_audio.extend(new_audio)

                quiet_time = (
                    now - last_motion
                ).total_seconds()

                recording_time = (
                    now - recording_start
                ).total_seconds()

                if (
                    quiet_time >= NO_MOTION_SECONDS
                    and recording_time >= MIN_RECORDING_SECONDS
                ):
                    log(
                        f"No motion for "
                        f"{NO_MOTION_SECONDS} seconds; "
                        "stopping recording"
                    )

                    writer.release()
                    writer = None

                    write_wav(
                        audio_file,
                        recorded_audio,
                    )

                    completed_file = merge_audio_video(
                        video_file,
                        audio_file,
                        final_file,
                    )

                    if (
                        completed_file.exists()
                        and completed_file.stat().st_size > 0
                    ):
                        upload_file(
                            completed_file,
                            remote_folder,
                        )

                        cleanup_old_recordings()

                    recording_start = None
                    last_motion = None
                    video_file = None
                    audio_file = None
                    final_file = None
                    remote_folder = None
                    recorded_audio = []
                    video_buffer.clear()

            time.sleep(0.01)

    finally:
        if writer is not None:
            writer.release()

        stop_audio.set()
        stop_process(video_process)
        stop_process(audio_process)


def main():
    PENDING.mkdir(
        parents=True,
        exist_ok=True,
    )

    LOGS.mkdir(
        parents=True,
        exist_ok=True,
    )

    try:
        run_recorder()

    except KeyboardInterrupt:
        log("Recorder stopped by user")

    except Exception as error:
        log(f"Fatal error: {error}")
        raise


if __name__ == "__main__":
    main()