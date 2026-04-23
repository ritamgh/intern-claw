<!-- Generated: 2026-04-24 | Files scanned: 42 | Token estimate: ~700 -->

# Architecture

Single-process asyncio app. Telegram bot + APScheduler share one event loop and one SQLite DB.

```
┌─────────────────────────────────────────────────┐
│                  claw.main                       │
│  asyncio.run() → signal-gated event loop         │
├──────────────┬──────────────────────────────────┤
│  Telegram Bot│  APScheduler (AsyncIOScheduler)  │
│  (polling)   │  • daily_digest cron 09:00 IST   │
│              │  • followup_scan interval 4h      │
│              │  • yc_ingest cron 09:30/14:00/20:00 │
│              │  • gmail_ingest interval 2h      │
│              │  • db_backup cron 02:00          │
├──────────────┴──────────────────────────────────┤
│        claw.db (SQLAlchemy async + aiosqlite)    │
│        SQLite WAL · busy_timeout=5000 · pool=1   │
└─────────────────────────────────────────────────┘
```

## Data Flow

```
User pastes URL → /ingest → url.py (fetch+extract+dedup) → Job row
                                                     → score_job() → Score row
                                                     → Telegram card with inline buttons

YC/HN scraper (cron 3×/day) → scrape_yc_jobs() → ingest_url() → Job+Score → notify
Gmail scanner (interval 2h) → scrape_gmail_jobs() → extract ATS URLs → ingest_url() → Job+Score → notify

User taps inline button → dispatch_callback()
  → resolve PendingAction (UUID, 24h TTL)
  → state transition via transition_stage() → EventLog

User taps /pack → generate_summary + generate_bullets + generate_outreach (parallel)
              → transition_stage(materials_ready) → pack card with apply button

User taps /apply → create_submission() [guards: materials_ready required]
              → /status command can update submission status through VALID_SUBMISSION_TRANSITIONS

DB backup (cron 02:00) → SQLite backup to backup_dir (keep last N days)
```

## Key Files

| File | Role |
|------|------|
| `claw/main.py` | Entry point, event loop, scheduler start/stop |
| `claw/config.py` | pydantic-settings, model routing, YC/Gmail/backup config |
| `claw/db.py` | Async engine, session factory, WAL pragmas, `retry_on_lock` |
| `claw/llm.py` | `complete(task, messages, schema?)` via litellm with primary+fallback |
| `claw/models.py` | 7 ORM tables + 4 enums |
| `claw/schemas.py` | Pydantic DTOs: JobExtract, LLMSemanticScore, ScoreBreakdown, ProfileData, ResumeData, BulletList, GeneratedPack |

## Module Boundaries

| Package | Purpose | Key Functions |
|---------|---------|---------------|
| `claw/ingest/` | URL, YC/HN, Gmail intake; de-dup + persist | `ingest_url()`, `ingest_html()`, `scrape_yc_jobs()`, `scrape_gmail_jobs()`, `_persist_extracted()` (shared) |
| `claw/scoring/` | Hybrid LLM+rules scoring | `score_job()` (async), `_score_*` (rule fallbacks), `explain_score()` |
| `claw/generation/` | Summary, bullets, outreach via Jinja2+LLM | `generate_summary()`, `generate_bullets()`, `generate_outreach(kind)`, `load_resume()` |
| `claw/tracker/` | Workflow transitions, submission status, audit log | `transition_stage()`, `update_submission_status()`, `create_submission()`, `create_pending_action()` |
| `claw/notify/` | Telegram handlers, callbacks, formatting | `build_application()` (13 commands), command handlers, `dispatch_callback()` |
| `claw/scheduler/` | APScheduler jobs (5 total) | `build_scheduler(app)`, digest, followup, YC, Gmail, backup jobs, `_score_and_notify_new_jobs()` |
