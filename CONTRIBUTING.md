# Contributing

Bug reports and pull requests are welcome. Keep reports focused and reproducible.

## Before opening an issue

- Check existing issues for the same problem.
- Include the Render/runtime context, the relevant sanitized log lines, and what you expected to happen.
- Remove email addresses, camera IDs, session tokens, Drive paths that reveal private information, and all secret contents.
- Never attach a Tapo session JSON, rclone config, or private recording.

## Pull requests

- Explain the behavior being changed and how you tested it.
- Keep credentials in environment variables or secret files. Do not add personal defaults.
- Run `python -m py_compile render_recorder.py tapo_view.py` before submitting.
- Keep README and `render.yaml` in sync when configuration changes.
