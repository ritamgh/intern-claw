<!-- AUTO-GENERATED from claw/config.py + .env.example — do not edit by hand -->
<!-- Generated: 2026-04-26 -->

# Environment Variables

Copy `.env.example` to `.env` and fill in required values before running.

## Required

| Variable | Type | Description |
|----------|------|-------------|
| `TELEGRAM_TOKEN` | string | Telegram bot token from @BotFather |
| `TELEGRAM_ALLOWED_USER_ID` | integer | Your Telegram user ID (bot only responds to this user) |
| `ANTHROPIC_API_KEY` | string | Anthropic API key (Claude models) |
| `OPENAI_API_KEY` | string | OpenAI API key (GPT models) |

## Optional — App Config

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite+aiosqlite:///./claw.db` | SQLAlchemy async DB URL |
| `TIMEZONE` | `Asia/Kolkata` | Timezone for scheduler cron times |
| `DIGEST_TIME` | `09:00` | Daily digest send time (HH:MM in TIMEZONE) |
| `FOLLOW_UP_DAYS` | `6` | Days after apply before follow-up is due |
| `LOG_LEVEL` | `INFO` | Logging verbosity: `DEBUG`, `INFO`, `WARNING`, `ERROR` |

## Optional — LangSmith Tracing

Tracing is disabled by default. Set `LANGSMITH_TRACING=true` and provide `LANGSMITH_API_KEY` to send spans and LiteLLM calls to LangSmith.

| Variable | Default | Description |
|----------|---------|-------------|
| `LANGSMITH_TRACING` | `false` | Enable LangSmith tracing |
| `LANGSMITH_API_KEY` | empty | LangSmith API key |
| `LANGSMITH_PROJECT` | `internship-claw` | LangSmith project name |
| `LANGSMITH_ENDPOINT` | empty | Optional custom LangSmith endpoint |

## Optional — Model Overrides

All default to sensible models. Override per task if needed.

| Variable | Default | Task |
|----------|---------|------|
| `MODEL_ORCHESTRATE` | `claude-opus-4-7` | Orchestration / high-level reasoning |
| `MODEL_SCORE_REASON` | `claude-haiku-4-5-20251001` | Job scoring with reasoning |
| `MODEL_EXTRACT` | `gpt-5.4-nano` | Job page extraction |
| `MODEL_SUMMARY` | `gpt-5.4-mini` | Role summary generation |
| `MODEL_BULLETS` | `gpt-5.4-mini` | Resume bullet tailoring |
| `MODEL_OUTREACH` | `gpt-5.4-mini` | Outreach email drafting |

## Optional — Job Scrapers

Controls for YC/HN, LinkedIn, Indeed, Glassdoor, and Naukri scrapers. All run concurrently via `asyncio.gather` on the same schedule (3x/day).

| Variable | Default | Description |
|----------|---------|-------------|
| `YC_INGEST_ENABLED` | `true` | Enable YC/HN job board scraping |
| `YC_BATCH_SIZE` | `20` | Max jobs to fetch per YC scan |
| `YC_SCORE_NOTIFY_THRESHOLD` | `40.0` | Min score to push YC jobs to Telegram |
| `PLATFORM_INGEST_ENABLED` | `true` | Master switch for all job scrapers |
| `PLATFORM_SCORE_NOTIFY_THRESHOLD` | `40.0` | Min score to push scraper jobs to Telegram |
| `PLATFORM_JOBSPY_HOURS_OLD` | `24` | Filter jobspy results by posting freshness (hours) |
| `PLATFORM_JOBSPY_MAX_PAGES` | `10` | Max pagination depth for jobspy adapter |

Individual scrapers can be toggled via `/scrapers set <key>=<value>` in Telegram (e.g. `linkedin_enabled=false`).

## Optional — Gmail Integration

Requires `pip install -e ".[gmail]"` and a one-time OAuth flow (`python -m claw.ingest.gmail auth`).

| Variable | Default | Description |
|----------|---------|-------------|
| `GMAIL_ENABLED` | `false` | Enable Gmail recruiter email scanning |
| `GMAIL_CREDENTIALS_FILE` | `credentials.json` | Google OAuth credentials path |
| `GMAIL_TOKEN_FILE` | `token.json` | Google OAuth token cache |
| `GMAIL_RECRUITER_LABEL` | `Recruiters` | Gmail label to scan for recruiter emails |

## Optional — Backup

| Variable | Default | Description |
|----------|---------|-------------|
| `BACKUP_DIR` | `backups` | Directory for nightly SQLite backups |
| `BACKUP_KEEP_DAYS` | `7` | Number of backup files to retain |
