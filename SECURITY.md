# Security policy

## Supported version

Only the latest version on the default branch is supported. This project is an independent community project and has no formal security response team.

## Report a vulnerability

Do not post credentials, session files, private recordings, or exploitable vulnerabilities in a public issue. Contact the repository owner through the private contact method listed on the GitHub profile. Include a concise description, affected file or version, and steps to reproduce without sharing real account secrets.

## Protect your credentials

- Never commit `session.json`, `tapo-session.json`, `rclone.conf`, `.env` files, passwords, or access tokens.
- If a Tapo session or rclone config is exposed, revoke or renew the relevant account authorization and replace the Render secret file.
- Do not share unredacted logs if they contain account identifiers or private paths.
- A public GitHub repository preserves its Git history. Deleting a secret from the latest commit does not remove it from earlier commits.
