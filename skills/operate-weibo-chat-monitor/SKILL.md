---
name: operate-weibo-chat-monitor
description: Safely inspect and operate the local Weibo Chat Monitor CLI or packaged Windows executable. Use when Codex needs to check monitor readiness, query stored messages, generate a summary or reply draft, create a backup, perform QR-code login, start monitoring, or explicitly enable a send-capable mode while protecting local secrets and chat privacy.
---

# Operate Weibo Chat Monitor

Use `scripts/invoke.ps1` as the only entry point. Select a packaged executable with `-Executable` or `WEIBO_MONITOR_EXE`. When the Skill remains inside the source repository, the wrapper may also use the repository build or Python entry point.

## Enforce the safety contract

- Default to `-Action status`. Treat every other action as opt-in.
- Never open, parse, search, copy, summarize, or print `.env`, `config.env`, cookie JSON, browser storage, API keys, webhook URLs, or credential-store contents. Never dump environment variables or raw process command lines. If a secret appears unexpectedly, redact it and do not repeat it.
- Never add runtime data or secrets to a prompt, commit, build artifact, Skill, or diagnostic report. Do not inspect the SQLite file directly; use the guarded query action.
- Minimize private chat output. Ask for a sender/time range and the smallest useful `-Limit`; do not paste stored messages into unrelated replies.
- Read `references/privacy.md` before login, AI processing, sending, packaging, or privacy review.
- Do not bypass the wrapper by invoking `main.py` or the executable directly.

## Choose an action

Run from the Skill directory or pass the script's absolute path. Always start the wrapper with a clean PowerShell process:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\invoke.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\invoke.ps1" -Executable "C:\Apps\WeiboChatMonitor\WeiboChatMonitor.exe" -Action query -Sender "name" -Limit 10
```

For a standalone Skill installation, pass `-Executable` on each call or set `WEIBO_MONITOR_EXE` to the packaged executable. Stop and report the wrapper's setup error if neither is available; do not search the user's disks for an executable.

- `status`: Check whether a runnable build and external configuration exist. Do not read their contents.
- `doctor`: Run the application's offline DPAPI, SQLite, and bundled-Chromium checks. It does not read chat data or contact Weibo.
- `query`: Read selected stored messages locally. Use narrow filters.
- `summary`: Send selected chat content to the configured AI provider and store the result in the local database. Explain this data flow, obtain explicit permission, then pass both `-ConfirmExternalProcessing PROCESS` and `-ConfirmWrite WRITE`. Markdown output is off by default; add `-SaveFile` only when the user explicitly requests a local summary file. Add `-Notify -ConfirmNotify NOTIFY` only after separate permission to send the generated summary to the configured Webhook.
- `comeback`: Send the selected message/context to the configured AI provider and print a draft. Obtain explicit permission, then pass `-ConfirmExternalProcessing PROCESS`. Omit `-Send` by default.
- `backup`: Create a local database backup only after explicit permission; pass `-ConfirmWrite WRITE`.
- `login`: Open an interactive Weibo login and save a local session cookie only after explicit permission; pass `-ConfirmWrite WRITE`.
- `run`: Start local monitoring only after explicit permission; pass `-ConfirmWrite WRITE`. By default the wrapper explicitly forwards `--no-summary`, so both current and older compatible executables capture locally without scheduled AI, Webhook notification, or Weibo sending. `-EnableSummary` opts into scheduled AI processing and requires `-ConfirmExternalProcessing PROCESS`; scheduled summaries are stored in the database without writing Markdown files. `-Notify` additionally requires `-EnableSummary` and the independent `-ConfirmNotify NOTIFY` gate. `-AutoReply` creates local console drafts and requires `PROCESS`; it does not send unless `-AutoSend` is also present.

To opt into scheduled AI summaries without Webhook notification:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\invoke.ps1" -Action run -EnableSummary -ConfirmWrite WRITE -ConfirmExternalProcessing PROCESS
```

To opt into both scheduled AI summaries and Webhook notification, obtain separate permission for both external destinations:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\invoke.ps1" -Action run -EnableSummary -Notify -ConfirmWrite WRITE -ConfirmExternalProcessing PROCESS -ConfirmNotify NOTIFY
```

## Gate all sending

Never infer authorization to send from a request to draft, summarize, monitor, or "handle" a message.

Before `comeback -Send`, state that the generated reply will be sent immediately, identify the configured target group without revealing identifiers or credentials, describe the requested style, and ask for explicit confirmation. Only after the user confirms this exact send action, pass `-Send -ConfirmSend SEND`.

Before `run -AutoReply -AutoSend`, explain that it enables ongoing unattended outbound messages and ask for explicit confirmation of that exact mode. Only after confirmation, pass all gates:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\invoke.ps1" -Action run -AutoReply -AutoSend -ConfirmWrite WRITE -ConfirmExternalProcessing PROCESS -ConfirmSend SEND -ConfirmAutoReply AUTO_REPLY
```

Treat a refusal, ambiguity, silence, or stale confirmation as no authorization. Stop rather than weakening a gate.

## Report results safely

Report the action, success or failure, and a non-sensitive next step. Do not claim that a message was delivered unless the application verifies it. Do not include local usernames, absolute data paths, group IDs, cookies, configuration values, or full private-message contents unless the user explicitly requested that exact content.
