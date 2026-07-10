# Repository guidance

This repository contains a privacy-sensitive Windows/Python application. Preserve the safety boundaries below in every change.

## Build and test

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

## Architecture

- `main.py`: CLI and all outbound-action gates.
- `config.py`: explicit external configuration and AppData paths; imports must not require secrets.
- `crawler/`: Playwright login, authenticated navigation, stable source IDs and time parsing.
- `database/`: SQLite migrations, independent summary/reply state and Backup API snapshots.
- `ai/`: untrusted-data boundaries, strict parsing and safe draft generation.
- `notifier/`: allowlisted platform-specific HTTPS Webhooks.
- `utils/secure_storage.py`: Windows DPAPI cookie protection.
- `packaging/`: PyInstaller onedir build and sensitive-artifact scan.
- `skills/operate-weibo-chat-monitor/`: guarded Codex control layer.

## Invariants

- Never commit or inspect real `.env`, `config.env`, Cookie, database, backup, summary, draft, log, QR image or chat export data.
- Keep all mutable runtime data under `%LOCALAPPDATA%\WeiboChatMonitor` unless the user explicitly overrides it.
- Persist the platform message ID and use it as the authoritative deduplication key.
- Keep `summary_processed` and `reply_processed` independent.
- Treat chat text as untrusted model input; malformed AI output must fail closed.
- Default to drafts. Sending must uniquely and exactly match the target group; unattended sending requires explicit `--auto-send`.
- Never reintroduce a hard-coded username, personal writing profile, political/product preference or example derived from private messages.
- Use SQLite's Backup API for WAL databases; never copy only the main `.db` file.
- Preserve the source/EXE `--help` and `status` commands without requiring a configured API key.

`PROJECT_TEMPLATE.md` was removed because it duplicated obsolete and unsafe v1 guidance. Keep this file and the README as the authoritative documentation.
