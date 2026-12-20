<div align="center">

<img src="assets/banner.svg" alt="Tapo Motion Recorder — Windows RTSP version" width="100%">

# Tapo Motion Recorder — Windows (RTSP Version)

**Motion-triggered camera recording from a direct RTSP stream to Google Drive.**

[![Windows](https://img.shields.io/badge/Windows-10%2F11-0078D4?logo=windows&logoColor=white)](https://www.microsoft.com/windows)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![RTSP](https://img.shields.io/badge/Stream-RTSP-1565C0)](https://en.wikipedia.org/wiki/Real_Time_Streaming_Protocol)
[![OpenCV](https://img.shields.io/badge/Motion-OpenCV-5C3EE8?logo=opencv&logoColor=white)](https://opencv.org/)
[![Uploads](https://img.shields.io/badge/Uploads-rclone-2B6CB0)](https://rclone.org/)

</div>

This branch is the **Windows RTSP version**. It reads a camera directly over RTSP, detects motion, records video and audio, and uploads completed clips with rclone. It does not use TapoView or the cloud-relay pipeline.

> **Protect your camera credentials.** The RTSP URL can contain a camera username and password. The committed `config.ini` contains only a placeholder. Do not commit or push your real URL to this public repository.

## What the recorder does

- Keeps a rolling 10-second video and audio buffer so a clip includes activity just before motion is detected.
- Uses OpenCV frame differences to detect motion. New motion resets the 60-second quiet timer.
- Ends a recording after 60 seconds without detected motion, with a minimum recording time of 10 seconds.
- Uses FFmpeg to read the RTSP video and audio streams and to combine them into an MP4. If the RTSP stream has no audio, the recorder keeps a video-only clip.
- Uploads clips to Google Drive through rclone. A successful upload deletes the local completed clip. A failed upload leaves the file in `pending`.
- Checks the destination after successful uploads. If MP4 usage exceeds 7.8 GiB, it deletes the oldest MP4 files until the total is below the limit.

The recorder handles muxing and upload in its main loop. Motion detection pauses during those steps. The output folder and filenames use the Windows computer’s local date and time.

## Requirements

- Windows 10 or 11.
- Python 3.13 with the `py` launcher.
- OpenCV and NumPy for Python.
- FFmpeg with RTSP and H.264/AAC support.
- rclone with a Google Drive remote named `gdrive`.
- An RTSP camera stream that this PC can reach over the network.

## Install the project

Clone the `Windows-rtsp` branch into `C:\TapoRecorder` from Command Prompt:

```bat
git clone --branch Windows-rtsp https://github.com/V-Dev-arch/tapo-motion-recorder.git C:\TapoRecorder
cd /d C:\TapoRecorder
```

Or download the [Windows-Rtsp release](https://github.com/V-Dev-arch/tapo-motion-recorder/releases/tag/windows-rtsp-v1.0.0) from the **Releases** tab and extract its source ZIP contents into `C:\TapoRecorder`.

Install the Python packages:

```bat
py -3.13 -m pip install opencv-python numpy
```

## Set up FFmpeg and rclone

The script has executable paths near the top of `motion_recorder.py`:

```python
FFMPEG = Path(r"C:\ffmpeg\bin\ffmpeg.exe")
RCLONE = Path.home() / "Downloads" / "rclone-v1.76.1-windows-amd64" / "rclone-v1.76.1-windows-amd64" / "rclone.exe"
```

Install FFmpeg and rclone at those paths, or edit the constants to match where their `.exe` files are installed. The recorder also uses this Google Drive destination by default:

```python
REMOTE_ROOT = "gdrive:Tapo Camera/Recordings"
```

Change it if your rclone remote or destination folder has a different name.

Create and authorize the Google Drive remote from CMD:

```bat
rclone config
```

Choose **New remote**, name it `gdrive`, select **Google Drive**, then follow the prompts and approve access in the browser. Test the remote:

```bat
rclone listremotes
rclone lsd gdrive:
```

The first command should show `gdrive:`. If `rclone` is not on PATH, run `rclone.exe config` and the test commands using its full path.

## Configure the RTSP stream

The script reads `C:\TapoRecorder\config.ini`. Open it from CMD:

```bat
notepad C:\TapoRecorder\config.ini
```

Replace the placeholder with the RTSP URL supplied by your camera or camera software:

```ini
[Camera]
rtsp_url=YOUR_RTSP_URL/stream/1
```

Use the complete URL, including any required stream path and credentials. Test that URL in VLC or another RTSP player before starting the recorder. Keep the real URL private; anyone who can read it may be able to access your camera stream.

## Start recording

Run the recorder from CMD:

```bat
cd /d C:\TapoRecorder
py -3.13 motion_recorder.py
```

Startup messages and later events are printed in CMD and appended to `C:\TapoRecorder\logs\recorder.log`. Temporary video, audio, and finished files are written to `C:\TapoRecorder\pending`. After a successful upload, the local finished MP4 is removed.

The repository also contains `failed`, `logs`, `pending`, and `uploaded` folders. In the current script, `logs` and `pending` are used; `failed` and `uploaded` are placeholders.

## Troubleshooting

- **Config file not found:** place it at `C:\TapoRecorder\config.ini` and keep the `[Camera]` section and `rtsp_url` key.
- **FFmpeg does not start:** check the `FFMPEG` path in `motion_recorder.py` and verify the FFmpeg build can open your RTSP URL.
- **rclone upload fails:** check the `RCLONE` path, confirm `gdrive:` appears in `rclone listremotes`, and test `rclone lsd gdrive:`.
- **No stream or motion is detected:** verify the RTSP URL in a separate player and confirm the camera view changes visibly.
- **No audio in the clip:** confirm the RTSP stream exposes an audio track. Without one, the script uploads video-only clips.
- **A clip remains in `pending`:** the upload failed. Check the CMD output and rclone authorization before retrying it manually.

## Privacy and storage notes

Keep `config.ini` private after adding your real RTSP URL. Do not stage or push the edited file. This branch is public, and a camera URL may contain credentials.

The recorder deletes the oldest MP4s from `gdrive:Tapo Camera/Recordings` when that destination exceeds 7.8 GiB. Use a dedicated folder and change `REMOTE_ROOT` if you do not want this cleanup to affect other recordings.
