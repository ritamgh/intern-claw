<!-- AUTO-GENERATED from claw/config.py + .env.example — do not edit by hand -->
<!-- Generated: 2026-04-23 -->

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
| `TIMEZONE` | `Asia/Kolkata` | Timezone for digest cron schedule |
| `DIGEST_TIME` | `09:00` | Daily digest send time (HH:MM in TIMEZONE) |
| `FOLLOW_UP_DAYS` | `6` | Days after apply before follow-up is due |
| `LOG_LEVEL` | `INFO` | Logging verbosity: `DEBUG`, `INFO`, `WARNING`, `ERROR` |

## Optional — Model Overrides

All default to sensible models. Override per task if needed.

| Variable | Default | Task |
|----------|---------|------|
| `MODEL_ORCHESTRATE` | `claude-opus-4-7` | Orchestration / high-level reasoning |
| `MODEL_SCORE_REASON` | `claude-sonnet-4-6` | Job scoring with reasoning |
| `MODEL_EXTRACT` | `gpt-5.4-nano` | Job page extraction |
| `MODEL_SUMMARY` | `gpt-5.4-mini` | Role summary generation |
| `MODEL_BULLETS` | `gpt-5.4-mini` | Resume bullet tailoring |
| `MODEL_OUTREACH` | `gpt-5.4-mini` | Outreach email drafting |
