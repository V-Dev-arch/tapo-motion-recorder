<div align="center">

<img src="assets/banner.svg" alt="Tapo Motion Recorder — cloud relay to Google Drive" width="100%">

# Tapo Motion Recorder — Windows

**Run the cloud-relay motion recorder locally on Windows and save clips to Google Drive.**

[![Windows](https://img.shields.io/badge/Windows-10%2F11-0078D4?logo=windows&logoColor=white)](https://www.microsoft.com/windows)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

</div>

This is the Windows edition of the Tapo cloud-relay motion recorder. It reads your Tapo camera through TapoView, keeps a rolling audio/video buffer, detects motion, and uploads MP4 clips to Google Drive through rclone. It does not require a local RTSP URL or Render. The Render edition is on the [`Render` branch](https://github.com/V-Dev-arch/tapo-motion-recorder/tree/Render).

> **Keep credentials private.** Tapo login creates a reusable session file, and rclone stores Google authorization tokens in its config file. Neither file belongs in GitHub. This project ignores `config.ini`, session JSON, rclone config files, logs, and recordings.

## What this edition does

- Receives the Tapo camera's cloud-relay stream and microphone audio. The Windows recorder uses a localhost TCP connection to move audio from TapoView to FFmpeg; it does not use POSIX file-descriptor passing.
- Keeps 10 seconds of rolling video and audio before detected motion.
- Uses OpenCV frame-difference detection. Further motion resets the 60-second no-motion timer.
- Writes audio/video locally, muxes them with FFmpeg, and uploads MP4 files using rclone.
- Deletes the temporary video, WAV, and final MP4 only after a successful upload. Failed-upload files remain in the local pending folder. Failed uploads are not automatically retried.
- Uses IST (UTC+05:30) timestamps and filenames. Oldest-first cleanup removes remote MP4 files if the destination exceeds the built-in 7.8 GiB threshold.

The recorder finalizes and uploads synchronously. Motion frames are not evaluated while muxing and uploading. Keep the PC awake, connected to the internet, and running the script. This hobby setup is not a guaranteed or uninterrupted recording service.

## Requirements

- Windows 10 or 11.
- Python 3.13 or later. During installation, enable **Add Python to PATH**.
- [FFmpeg for Windows](https://ffmpeg.org/download.html#build-windows), with `ffmpeg.exe` available on PATH. Confirm with `ffmpeg -version`.
- [rclone for Windows](https://rclone.org/downloads/), with `rclone.exe` available on PATH. Confirm with `rclone version`.
- A Tapo camera/account with permission to view the camera, and a Google account for destination storage.
- An internet connection. TapoView authenticates through the Tapo cloud service.

## 1. Open the project in Command Prompt

Download the [Windows release](https://github.com/V-Dev-arch/tapo-motion-recorder/releases/tag/windows-v1.0.0) from the **Releases** tab and extract its source ZIP. Or clone the `Windows` branch from CMD:

```bat
cd /d "%USERPROFILE%\Downloads"
git clone --branch Windows https://github.com/V-Dev-arch/tapo-motion-recorder.git
cd tapo-motion-recorder
```

For a release ZIP, open **Command Prompt (CMD)** in the extracted folder containing `tapo_view.py`.

Install Python dependencies:

```bat
py -3.13 -m pip install -r requirements.txt
```

If `py -3.13` is not recognized, reinstall Python and select the option to add it to PATH. If FFmpeg or rclone commands are not recognized, add their `bin` folders to PATH or configure full executable paths later in `config.ini`.

## 2. Sign in to Tapo from CMD

Run the camera list command with your own Tapo account email:

```bat
py -3.13 tapo_view.py list --email YOUR_TAPO_EMAIL
```

On first login, TapoView asks for the password using a hidden prompt. Type it and press Enter; the characters are not displayed. Complete any Tapo verification step when prompted. The command prints camera IDs, models, and aliases. Copy the exact `deviceId` for the camera you want to record.

The saved session is normally at:

```text
%USERPROFILE%\.config\tapo-cli\session.json
```

Check that it exists:

```bat
dir "%USERPROFILE%\.config\tapo-cli\session.json"
```

Treat the session as a password. Do not share or commit it. If Tapo rejects it later, rerun the list command, complete login/MFA again, then start the recorder with the renewed session.

## 3. Authorize Google Drive with rclone from CMD

Start rclone's interactive configuration:

```bat
rclone config
```

Choose **New remote**, name it `gdrive`, select **Google Drive**, and follow the prompts. When rclone opens a browser, sign in to the Google account that should receive clips and approve access. The exact menu prompts can vary by rclone version.

Confirm the remote and test access:

```bat
rclone listremotes
rclone config file
rclone lsd gdrive:
```

The remote list should show `gdrive:`. The config file path is printed by `rclone config file` and is commonly `%APPDATA%\rclone\rclone.conf`. It contains Google authorization tokens; keep it private. The recorder uses rclone's normal Windows config automatically, or you can set a custom path in `config.ini`.

## 4. Configure this copy

Create your local config file from the safe template and open it in Notepad:

```bat
copy config.ini.example config.ini
notepad config.ini
```

Set the values in `config.ini`:

- `[Tapo] email`: the Tapo account email used in step 2.
- `[Tapo] device_id`: the camera `deviceId` printed by the list command.
- `[Storage] remote_root`: the destination, such as `gdrive:Tapo Motion Recordings`.
- `[Storage] rclone_config`: optional. Leave it blank to use rclone's standard Windows config path.
- `[Tools] ffmpeg` and `[Tools] rclone`: leave as command names when they are on PATH, or enter full paths to their `.exe` files.

`config.ini` contains setup values only. Do not put your Tapo password, session JSON, or Google tokens in it. The TapoView session and rclone configuration stay in their normal local files.

## 5. Start the recorder

From CMD in the project folder, run:

```bat
run_windows.bat
```

Or run it directly:

```bat
py -3.13 windows_recorder.py
```

The first logs should show startup, the 10-second buffer, Tapo camera/audio metadata, and video reception. When motion is detected, the recorder writes into the `pending` folder under `%USERPROFILE%\TapoMotionRecorder`. After 60 seconds without detected motion, it finalizes, uploads to the destination, and removes local temporary files after upload success. The logs are also written to `%USERPROFILE%\TapoMotionRecorder\logs\recorder.log`.

Leave the Command Prompt window and PC running. Windows sleep, shutdown, network loss, or process failure interrupts monitoring. A restart may lose any pending local files.

## Troubleshooting

- **`ffmpeg` or `rclone` not found:** add the executable directory to PATH, reopen CMD, and verify with `ffmpeg -version` or `rclone version`. Alternatively, set full paths under `[Tools]`.
- **Tapo session missing or login fails:** run `py -3.13 tapo_view.py list --email YOUR_TAPO_EMAIL` in CMD, enter your password at the hidden prompt, and complete verification. Confirm the session exists at the path above.
- **Camera ID error:** copy the exact `deviceId` column from the `list` output into `[Tapo] device_id`.
- **Google Drive upload fails:** run `rclone listremotes` and `rclone lsd gdrive:`. Confirm the configured remote name matches the beginning of `remote_root` and reauthorize with `rclone config` if needed.
- **Relay/video decoder ends:** the recorder attempts to restart the relay. Check internet connectivity and the nearby `tapo-view` or FFmpeg error lines in CMD and `logs\recorder.log`.
- **No motion is logged:** verify the camera view changes visibly and that the startup log reports video reception. Logs are event-oriented; long quiet periods are not a stream-health heartbeat.
- **No sound in the clip:** confirm the camera microphone is enabled, then play a downloaded MP4 in a player that supports AAC audio.
- **Session expired:** rerun TapoView's `list` command and start the recorder again.

## Security and privacy

The Tapo session JSON and rclone config grant access to private accounts. Protect them, never attach them to issues, and renew them if exposed. The `Windows` branch includes fixed client-protocol signing constants needed by this TapoView implementation; these are not your Tapo password, session token, or Google authorization tokens.

This is an independent community project. It is not affiliated with or endorsed by TP-Link, Tapo, Google, rclone, or Render. Tapo cloud changes may break compatibility. Use only with cameras and accounts you are authorized to access, and review the terms that apply to your accounts and location.

## License

MIT. See [LICENSE](LICENSE).
