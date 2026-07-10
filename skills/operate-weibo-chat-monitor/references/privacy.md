# Privacy and secret-handling reference

## Data locations

Treat the following as private runtime data, never as project assets:

- `%LOCALAPPDATA%\WeiboChatMonitor\config.env` or the path selected by `WEIBO_MONITOR_CONFIG`
- Cookie and QR-code files under the application data directory
- SQLite databases and their `-wal`/`-shm` companions
- Backups, summaries, drafts, and logs

The packaged application must keep mutable data under `%LOCALAPPDATA%\WeiboChatMonitor` by default. `WEIBO_MONITOR_HOME` may select another external directory. Never copy these locations into the repository, Skill, `dist`, or a support bundle.

## Prohibited handling

Never read or display API keys, cookies, authorization headers, webhook URLs, complete environment dumps, browser profiles, or credential-store records. Never ask the user to paste a secret into chat. If configuration must be diagnosed, report only whether a required key is present and whether a value passes non-secret validation.

Do not use shell searches that traverse `.env`, `config.env`, cookie files, databases, logs, backups, or browser data. Do not expose secrets in command-line arguments, screenshots, exception text, generated summaries, or commit history.

## External data flows

- Summary and reply generation can send group-message content, sender names, and nearby context to the configured AI provider.
- Webhook notification sends generated summaries to a separately configured external service. The Skill exposes it only through `-Notify -ConfirmNotify NOTIFY`; monitoring additionally requires `-EnableSummary` and the AI-processing gate.
- Login and monitoring connect to Weibo and use a locally stored session cookie.
- `comeback -Send` and `run -AutoReply -AutoSend` publish content to the configured Weibo group. `-AutoReply` alone only prints drafts locally.

Explain the relevant data flow before invoking it. Obtain explicit permission for AI processing. Obtain separate permission for Webhook notification, each immediate Weibo send, and unattended automatic reply mode; one destination's permission never authorizes another.

## Safer operating defaults

- Prefer local `status` and narrowly filtered `query` operations.
- Limit query output and omit unrelated message text from reports.
- Generate drafts without sending.
- Keep Markdown summary-file output disabled unless the user explicitly requests a file.
- Keep automatic reply disabled.
- Keep scheduled AI summaries disabled during monitoring unless explicitly requested.
- Keep webhook notification disabled unless the user separately requests it.
- Use a dedicated low-privilege account when possible, rotate a suspected exposed session, and retain logs/backups only as long as needed.
- Validate the target group in the application before any outbound action. A confirmation token is a guardrail, not proof that Weibo delivered to the intended destination.

## Packaging review

Before distributing a build, inspect the PyInstaller analysis and output file list for unexpected runtime data. The spec may include application code, Python dependencies, Playwright driver data, and Chromium only. It must not include `.env`, `config.env`, cookie JSON, databases, logs, backups, summaries, drafts, QR screenshots, or user browser profiles.
