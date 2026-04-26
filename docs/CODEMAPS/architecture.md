<!-- Generated: 2026-04-26 | Files scanned: 51 | Token estimate: ~1000 -->

# Architecture

Single-process asyncio app. Telegram bot + APScheduler share one event loop and one SQLite DB.

```
┌──────────────────────────────────────────────────────────┐
│                      claw.main                           │
│  asyncio.run() → signal-gated event loop                 │
├────────────────┬─────────────────────────────────────────┤
│  Telegram Bot  │  APScheduler (AsyncIOScheduler)         │
│  (polling)     │  • daily_digest cron 09:00 IST          │
│  + _logged_*   │  • followup_scan interval 4h            │
│  wrappers      │  • scraper_ingest cron 09:45/14:30/20:30│
│  + error       │  • gmail_ingest interval 2h             │
│  handler       │  • db_backup cron 02:00                 │
├────────────────┴─────────────────────────────────────────┤
│         claw.db (SQLAlchemy async + aiosqlite)            │
│         SQLite WAL · busy_timeout=5000 · pool=1           │
├──────────────────────────────────────────────────────────┤
│         claw.tracing (LangSmith — optional)               │
│         @traceable decorator + configure_langsmith()      │
│         No-op fallback when LANGSMITH_TRACING != true     │
└──────────────────────────────────────────────────────────┘
```

## Data Flow

```
User pastes URL → /ingest → url.py (fetch+extract+dedup) → Job row
                                                     → score_job() → Score row
                                                     → Telegram card with inline buttons

Scraper ingest (cron 3×/day) → scrape_all_platforms(config, profile=profile)
  ├─ YC/HN (yc.py)                     ┐
  ├─ LinkedIn/Indeed/Glassdoor          ├─ asyncio.gather (concurrent)
  │  (jobspy_adapter.py)                │  each calls qualify_scraped_job()
  └─ Naukri (naukri.py)                ┘  → score + threshold filter + stats
  → _score_and_notify_new_jobs() + _suppress_discovered_scraper_noise()
  → Telegram notification with detailed stats

Gmail scanner (interval 2h) → scrape_gmail_jobs() → extract ATS URLs → ingest_url() → Job+Score → notify

User taps inline button → dispatch_callback()
  → resolve PendingAction (UUID, 24h TTL)
  → state transition via transition_stage() → EventLog

User taps /pack → generate_summary + generate_bullets + generate_outreach (parallel)
              → transition_stage(materials_ready) → pack card with apply button

User taps /apply → create_submission() [guards: materials_ready required]
              → /status updates through VALID_SUBMISSION_TRANSITIONS
```

## Observability

- All commands: `_logged_command()` (start/done/failed + elapsed_ms)
- All callbacks: `_logged_callback()` (start/done/failed + action + elapsed_ms)
- All scheduler jobs: `_logged_scheduler_job()` (start/done/failed + elapsed_ms + result)
- Global error handler `_log_error` logs exceptions with traceback
- Format: `HH:MM:SS LEVEL [module] message`; httpx/httpcore suppressed
- **LangSmith tracing**: `@traceable` on `score_job()` and `_complete_traced()` — captures inputs/outputs when enabled
- LLM calls log task, model, input_tokens, cache_hit, latency

## Key Files

| File | Role |
|------|------|
| `claw/main.py` | Entry point, event loop, scheduler start/stop |
| `claw/config.py` | pydantic-settings, model routing, scraper/Gmail/backup/LangSmith config |
| `claw/db.py` | Async engine, session factory, WAL pragmas, `retry_on_lock` |
| `claw/llm.py` | `complete(task, messages, schema?)` via litellm with primary+fallback + LangSmith tracing |
| `claw/models.py` | 7 ORM tables + 4 enums (incl. `JobStage.not_scored`) + `FOLLOWUP_PENDING_STATUSES` |
| `claw/schemas.py` | Pydantic DTOs + `SubmissionNoteEntry`, `parse_submission_notes()` |
| `claw/time_utils.py` | UTC helpers: `utc_now()`, `ensure_utc()` |
| `claw/logging.py` | structlog + stdlib config, PII redaction, httpx/httpcore suppression |
| `claw/tracing.py` | LangSmith `@traceable` wrapper with no-op fallback, `compact_text()`, `model_summary()` |

## Module Boundaries

| Package | Purpose | Key Functions |
|---------|---------|---------------|
| `claw/ingest/` | Multi-source job intake (URL, Gmail); de-dup + persist | `ingest_url()`, `ingest_html()` |
| `claw/ingest/scrapers/` | Job scrapers — concurrent via `asyncio.gather`, with qualification pipeline | `scrape_all_platforms()`, `scrape_yc_jobs()`, `scrape_jobspy()`, `scrape_naukri()`, `qualify_scraped_job()`, `ScraperConfig`, `ScraperStats`, `ScraperResults` |
| `claw/scoring/` | Hybrid LLM+rules scoring with scraper signal awareness + score explanation | `score_job()` (async), `_score_*` (rule fallbacks), `explain_score()`, `fuzzy_match_skills()` |
| `claw/generation/` | Summary, bullets, outreach via Jinja2+LLM | `generate_summary()`, `generate_bullets()`, `generate_outreach(kind)`, `load_resume()` |
| `claw/tracker/` | Workflow transitions, submission status, audit log, job editing | `transition_stage()`, `update_submission_status()`, `create_submission()`, `create_pending_action()`, `unsnooze_job()` |
| `claw/notify/` | Telegram handlers (split by domain), callbacks, formatting, UI, logging | `build_application()` (19 commands + error handler), `dispatch_callback()` |
| `claw/scheduler/` | APScheduler jobs (5 total) + scraper noise cleanup | `build_scheduler(app)`, `_score_and_notify_new_jobs()`, `_suppress_discovered_scraper_noise()` |

## Notify Package Structure (refactored)

```
claw/notify/
  handlers.py          — re-export facade (backward compat)
  _compat.py           — dependency injection layer for tests
  commands_common.py   — _auth()
  commands_ingest.py   — /ingest, /ingest_html
  commands_jobs.py     — /top, /list, /job, /snoozed, /unsnooze, /edit, /note, /restore, /status
  commands_pack.py     — /pack, /apply
  commands_profile.py  — /start, /help, /profile
  commands_digest.py   — /followups, /digest
  commands_scrapers.py — /scrapers
  ui.py                — keyboards, list filters, helpers (extracted from handlers)
  callbacks.py         — inline button dispatch
  formatting.py        — Markdown card renderers
  telegram_app.py      — Application builder + _logged_* wrappers + error handler
```
