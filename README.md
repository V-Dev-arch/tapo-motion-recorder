<div align="center">

<img src="assets/banner.svg" alt="Tapo Motion Recorder — cloud relay to Google Drive" width="100%">

# Tapo Motion Recorder (Render Version)

**Motion-triggered Tapo camera recordings on Render, saved to Google Drive.**

[![Deploy on Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Container-Docker-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

</div>

This project reads a Tapo camera through its cloud relay, detects motion, records buffered audio and video, combines them into MP4, and uploads each recording to Google Drive with rclone. It is an independent community project. It is not affiliated with or endorsed by TP-Link, Tapo, or Render.

> **Read this first:** this is a self-hosted project for people comfortable with camera-account access, cloud credentials, and deployment settings. You will sign into Tapo and Google Drive on your own Windows PC first. You then upload the resulting session/config files to Render as secret files. Never commit those files or paste their contents into an issue or chat.

## What it does

- Connects to a Tapo camera through TapoView's cloud-relay client. It does not use a local RTSP URL.
- Keeps a rolling 10-second audio and video buffer, so a motion-triggered clip includes footage from before detection.
- Uses OpenCV motion detection. Continued motion resets the 60-second quiet timer.
- Muxes the camera microphone audio with video using FFmpeg.
- Uploads MP4 files to the chosen rclone remote. Local temporary files are removed only after a successful upload.
- Keeps the recorder's timestamps and file names in India Standard Time (IST, UTC+05:30).
- Provides `/healthz` for a basic web-process health check.

The recorder finalizes and uploads synchronously. It is not designed to keep evaluating motion while a clip is being muxed or uploaded. Render's free services and filesystem are ephemeral, and the project cannot guarantee zero recording gaps or preserve pending local files through a restart.

## Requirements

- A Tapo camera and a Tapo account that can view it.
- A Windows PC for the initial Tapo session and rclone Google Drive authorization.
- Python 3.13 or later on that PC.
- rclone on that PC, with a Google Drive remote named `gdrive` (or your own remote name).
- A GitHub account connected to Render.
- A Render account. The included Blueprint requests the free web-service plan; Render plan behavior and limits can change.

## 1. Sign in to Tapo from Windows Command Prompt

This creates the reusable TapoView session file that Render will need. Run the commands in **Command Prompt (CMD)**, not in a browser address bar. Substitute your own Tapo account email for `YOUR_TAPO_EMAIL`.

1. Install Python 3.13 from [python.org](https://www.python.org/downloads/windows/). During setup, enable **Add python.exe to PATH**.
2. Download the [Render release](https://github.com/V-Dev-arch/tapo-motion-recorder/releases/tag/render-v1.0.0) from the **Releases** tab and extract its source ZIP, or clone the `Render` branch from CMD:

   ```bat
   cd /d "%USERPROFILE%\Downloads"
   git clone --branch Render https://github.com/V-Dev-arch/tapo-motion-recorder.git
   cd tapo-motion-recorder
   ```

   For the release ZIP, open CMD in the extracted folder containing `tapo_view.py` before continuing.

3. Install the Python dependency used by the Tapo login script:

   ```bat
   py -3.13 -m pip install requests
   ```

4. List your cameras. This first command asks for your Tapo password with a hidden prompt. Type it and press Enter; the characters will not appear on screen.

   ```bat
   py -3.13 tapo_view.py list --email YOUR_TAPO_EMAIL
   ```

5. If Tapo asks for verification, follow the prompt and enter the code delivered by Tapo. The command prints a table containing `deviceId`, model, and camera alias. Copy the `deviceId` for the camera you want to record.
6. Confirm that the saved session file exists:

   ```bat
   dir "%USERPROFILE%\.config\tapo-cli\session.json"
   ```

   This JSON file contains a reusable account token. Protect it like a password. Do not open it in a public issue, commit it, or send its contents to anyone. If login fails, check your email/password and Tapo verification method, then retry the `list` command.

## 2. Authorize Google Drive with rclone in CMD

1. Download the Windows rclone release from [rclone.org/downloads](https://rclone.org/downloads/) and extract it. Open CMD in the folder containing `rclone.exe`, or use its full path in the commands below.
2. Start the interactive configuration:

   ```bat
   rclone.exe config
   ```

   If `rclone` is on your PATH, `rclone config` also works.
3. Choose **New remote**, name it `gdrive`, choose **Google Drive**, and follow the prompts. When rclone asks for browser authorization, allow it to open your browser, sign into the Google account that should receive recordings, and approve access. Choose the default options unless you have a specific Drive setup.
4. Check the remote and identify the configuration file:

   ```bat
   rclone.exe listremotes
   rclone.exe config file
   ```

   The remote list should include `gdrive:`. The config path is commonly `%APPDATA%\rclone\rclone.conf`.
5. Test access before deploying. This lists the top level of the authorized Drive:

   ```bat
   rclone.exe lsd gdrive:
   ```

   The `rclone.conf` file contains Google authorization tokens. Keep it private.

## 3. Create a public GitHub copy

1. Fork this repository or use **Use this template** if enabled. You can also create your own repository and push these files.
2. Keep the source code public if you want to use the included Render Blueprint directly. Do not add `session.json`, `rclone.conf`, `.env` files, passwords, or tokens.
3. Connect the repository to Render. The Blueprint file is `render.yaml` at the repository root.

The `.gitignore` and `.dockerignore` exclude common secret and temporary-file names. They are safeguards, not a substitute for checking what you commit.

## 4. Deploy the Blueprint on Render

1. In Render, choose **New → Blueprint** and select your repository and branch. Render reads the `render.yaml` file and shows the proposed service.
2. Set the Blueprint values when prompted:
   - `TAPO_EMAIL`: the email address for the Tapo account used in step 1.
   - `TAPO_DEVICE_ID`: the camera's exact `deviceId` from the `list` output.
   - `REMOTE_ROOT`: the rclone destination. The starter value is `gdrive:Tapo Motion Recordings`. You can change it to another folder or remote name that exists in your rclone config.
3. Before deploying, open the service's **Environment → Secret Files** settings and add these two files. Use the exact paths shown:

   | Secret file name | Contents copied from your Windows PC | Container path |
   | --- | --- | --- |
   | `tapo-session.json` | `%USERPROFILE%\.config\tapo-cli\session.json` | `/etc/secrets/tapo-session.json` |
   | `rclone.conf` | The file path printed by `rclone config file` | `/etc/secrets/rclone.conf` |

   Add the actual file through Render's Secret Files upload control. Do not put the file contents into environment variables or source code. Render mounts secret files read-only. The container copies the rclone config to private writable temporary storage at startup.
4. Save the secret files, then deploy the service. The first startup should log that it is starting, keeping a 10-second buffer, connecting to Tapo, and receiving video/audio metadata. If startup fails, review the first error in Render logs and confirm the two secret file names and environment values.
5. Check `https://YOUR-SERVICE.onrender.com/healthz`. HTTP 200 confirms the web process is responding; it does not prove that the camera stream is flowing or that recordings are uploading.
6. Watch the service logs for motion, finalization, upload success, cleanup, and any relay restart or error events. Trigger a test motion and verify the resulting MP4 in Google Drive, including audio, before relying on the service.

## Optional: keep a free Render service awake

If you do not want to use a paid Render service plan, you can try the third-party [Automator Telegram bot](https://t.me/Automator_6789bot). After deploying, open the bot and add your service URL, preferably the health endpoint: `https://YOUR-SERVICE.onrender.com/healthz`. The bot is described as pinging the URL every 12 minutes. It is not operated or supported by Render, and using it does not guarantee uninterrupted service.

**Free-hours warning:** Render includes 750 Free instance hours per workspace per calendar month. A Free web service consumes hours while it is running; keeping this recorder awake can use most of that allowance by itself. Other Free services in the same workspace share the allowance. If the workspace uses all 750 hours, Render suspends its Free web services until the next month. Check [Render's Free instance documentation](https://render.com/docs/free#monthly-usage-limits) and your [workspace usage dashboard](https://dashboard.render.com/billing) before relying on keep-alive pings. Free services can still restart, and their local temporary files are ephemeral.

## Tapo session renewal

The session can expire or Tapo may ask for verification again. On your Windows PC, rerun `py -3.13 tapo_view.py list --email YOUR_TAPO_EMAIL`, complete login/MFA, and upload the newly written `session.json` to Render as the same secret file. Restart or redeploy the service so it reads the new file.

## Settings and behavior

| Setting | Default | Meaning |
| --- | --- | --- |
| `TAPO_EMAIL` | Required | Tapo account email; used by TapoView to validate the saved session. |
| `TAPO_DEVICE_ID` | Required | Exact camera ID printed by the TapoView `list` command. |
| `REMOTE_ROOT` | `gdrive:Tapo Motion Recordings` | rclone destination root. |
| `TAPO_SESSION_SECRET_FILE` | `/etc/secrets/tapo-session.json` | Optional override for the mounted Tapo session path. |
| `RCLONE_CONFIG_SECRET_FILE` | `/etc/secrets/rclone.conf` | Optional override for the mounted rclone config path. |
| `RECORDER_BASE` | `/tmp/tapo-recorder` | Temporary working directory. Render local storage is ephemeral. |

The recorder keeps at least 10 seconds of video/audio before motion. It continues the same clip while motion recurs and finalizes after 60 seconds without detected motion, subject to a 10-second minimum clip duration. Remote recordings are pruned oldest-first when their combined size exceeds the built-in 7.8 GiB threshold. Verify the code and adjust these defaults to suit your own use.

The source video, source audio, and final MP4 are removed only after a successful upload. If muxing or upload fails, available files remain in temporary storage for diagnosis; the recorder does not automatically retry a failed upload. A Render restart can erase temporary storage.

## Troubleshooting

- **`Missing /etc/secrets/tapo-session.json`:** add a Render Secret File named exactly `tapo-session.json` and set its contents from your locally authenticated session file.
- **`Missing /etc/secrets/rclone.conf`:** add a Render Secret File named exactly `rclone.conf`. Confirm `gdrive:` appears in `rclone listremotes` locally and the config belongs to that remote.
- **Tapo login or verification fails:** run the `list` command in CMD again and follow the live prompt. Tapo may send verification through an already-signed-in device or another configured method.
- **A relay ends and restarts:** the recorder retries the stream. A relay reconnect is different from a Render container restart. Check the nearby Render events and logs to tell them apart.
- **No motion event appears:** the log is event-oriented and has no continuous frame heartbeat. Quiet logs do not by themselves prove that the camera stream stopped. Check for the startup “receiving video” line and test motion in the camera's view.
- **Upload fails:** inspect rclone errors, the remote name and folder in `REMOTE_ROOT`, Google authorization, and the Render network/runtime limits. Temporary files are deleted only after a successful upload.
- **Audio is missing:** confirm the camera microphone is enabled, then test a downloaded recording. Tapo models and firmware can expose different stream capabilities.

## Security and privacy

The Tapo session JSON and rclone config grant access to private accounts. Store them only in a password manager or Render Secret Files, rotate/renew them if exposed, and never attach them to public issues. Do not paste credentials into Render logs or commit them to GitHub. Public repositories expose their complete Git history, so secrets must never be committed. The source also contains fixed client-protocol signing constants used by this TapoView implementation; these are not your Tapo password, session token, or Google authorization tokens.

This software uses Tapo's cloud service and a protocol compatible with the Tapo app. Changes to TP-Link's cloud service may break it. Use it only with cameras and accounts you are authorized to access. Review TP-Link and Google terms that apply to your account and location.

## License

The repository is licensed under the MIT License. The independent project name and logos do not imply endorsement by TP-Link, Tapo, Render, Google, or rclone. Third-party service names and marks belong to their owners.
