# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Weibo group chat auto-capture and AI summary/comeback system. Python 3.10+ with Playwright browser automation, SQLite storage, DeepSeek API for AI features, APScheduler for scheduling.

## Build & Run

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env   # then edit .env with real values
python main.py login   # QR code login
python main.py run     # start monitoring
```

## Architecture

```
main.py (CLI entry, argparse subcommands: login/run/summary/comeback/query/backup)
  ├── config.py          — all settings from .env, validated at import
  ├── crawler/
  │   ├── weibo_login.py — Playwright QR login, cookie save/load
  │   └── chat_crawler.py — message capture with anti-detection, dedup, reconnect
  ├── database/db_manager.py — SQLite (messages + summaries tables), backup, query
  ├── ai/
  │   ├── summarizer.py  — DeepSeek API via openai lib, 3-retry with backoff
  │   └── comeback.py    — 4 styles: sharp/sarcastic/humorous/rational
  ├── scheduler/task_scheduler.py — APScheduler: crawl(30s) + summary(60min) + backup(daily 3am)
  ├── notifier/notifier.py — optional DingTalk/WeChat Work webhook
  └── utils/
      ├── logger.py      — console + daily rotating file
      └── helpers.py     — random_delay, UA rotation, file utils
```

## Key Design Decisions

- **Deduplication**: messages keyed on (group_id, sender_id, content, send_time) — exact match skips insert
- **Cookie persistence**: saved to `data/cookies/weibo_cookies.json`, reloaded on startup, re-login only when missing/expired
- **Anti-detection**: random 1-3s delays, rotating User-Agent pool, headless Chromium
- **Message selectors**: multiple CSS selector fallbacks in case Weibo changes DOM structure
- **API retry**: 3 attempts with exponential backoff (2s, 4s, 8s)
- **Error isolation**: scheduler jobs catch all exceptions so one failure doesn't kill the process
