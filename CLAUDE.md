# InternClaw — Internship Copilot

## Environment

- **Conda env**: `openclaw` (Python 3.12)
- **Activate**: `conda activate openclaw`
- **Install**: `pip install -e .`
- **Run**: `make run` or `python -m claw.main`
- **Test**: `make test`

## Commands

| Command | What it does |
|---------|-------------|
| `make run` | Start the bot (`python -m claw.main`) |
| `make test` | Run pytest with verbose output |
| `make lint` | Ruff check + format check |
| `make format` | Ruff format + auto-fix |
| `make migrate` | Run alembic migrations |
| `make migration msg="desc"` | Auto-generate a new migration |

## Architecture

Single-process asyncio app:
- `Telegram Application` (python-telegram-bot v22+) handles user commands + inline buttons
- `APScheduler AsyncIOScheduler` runs daily digest (09:00 IST), follow-up scanner (4h), YC scrape (3×/day), Gmail scan (2h), nightly backup (02:00)
- Both share one SQLAlchemy async session factory → `claw.db`

## Key Files

| File | Purpose |
|------|---------|
| `claw/main.py` | Entry point — event loop + signal handling |
| `claw/config.py` | pydantic-settings, model routing, YC/Gmail/backup config |
| `claw/db.py` | Async engine, session factory, WAL pragmas, `retry_on_lock` |
| `claw/llm.py` | `complete(task, messages, schema?)` via litellm |
| `claw/models.py` | 7 ORM tables + 4 enums |
| `claw/schemas.py` | Pydantic DTOs: JobExtract, LLMSemanticScore, ScoreBreakdown, ProfileData, ResumeData, BulletList, GeneratedPack |
| `claw/scoring/rules.py` | `score_job()` (async) — hybrid LLM + rules |
| `claw/notify/handlers.py` | Telegram command handlers — all commands including `/status`, `/ingest_html` |
| `claw/notify/callbacks.py` | Inline button dispatch — PendingAction-first (UUID) + legacy `action:payload` + `sub_status` |
| `claw/generation/` | `generate_summary()`, `generate_bullets()`, `generate_outreach(kind)`, `load_resume()` |
| `claw/tracker/service.py` | `transition_stage()`, `update_submission_status()`, `create_submission()`, `create_pending_action()` |
| `claw/ingest/yc.py` | YC/HN jobs page scraper — filters seniors, extracts ATS links |
| `claw/ingest/gmail.py` | Gmail recruiter label scanner — ATS URL extraction, OAuth flow |
| `claw/scheduler/jobs.py` | APScheduler jobs: digest, followups, YC ingest, Gmail ingest, DB backup |

## Key Invariants

1. **UserProfile YAML is a one-time seed.** DB row is authoritative after `/start`. Only `/profile reseed` (confirm-gated via PendingAction) re-reads the YAML.
2. **JobWorkflow ≠ Submission.** Pre-submit pipeline state lives in `JobWorkflow.stage`; post-submit lifecycle lives in `Submission.status`. These are separate tables that never contradict.
3. **Snooze does not change stage.** `JobWorkflow.snoozed_until` suppresses the job from `/top`, digests, and reminders without modifying `stage`.
4. **No Submission row → job is pre-submit.** All pre-submit surfaces (top, list, digest) exclude jobs with a `Submission` row.
5. **All user approvals go through PendingAction rows.** UUID = Telegram callback_data. TTL = 24h.
6. **De-dup is two-tier.** Hard match on `canonical_link_hash`; soft match on `dedupe_fingerprint` + freshness window. Soft matches update `source_metadata` rather than inserting a duplicate.
7. **Stage transitions are enforced.** `transition_stage()` validates against `VALID_TRANSITIONS` — never write `wf.stage` directly. `create_submission()` requires `stage == materials_ready`.
8. **Submission status transitions are enforced.** `update_submission_status()` validates against `VALID_SUBMISSION_TRANSITIONS`. Terminal statuses (`rejected`, `accepted`, `declined`) have no exits.
9. **Error-status Job rows are deleted on re-ingest.** A previous failed fetch does not permanently block a URL from being re-ingested.
10. **All ingest paths share one de-dup layer.** URL, YC scrape, Gmail, and `/ingest_html` all call `_persist_extracted()` — same hard+soft de-dup, same fingerprint.

## SQLite Concurrency

WAL mode + busy_timeout=5000 + short-lived sessions + @retry_on_lock + APScheduler max_instances=1.
LLM calls must happen *outside* session blocks.

## Scoring

Hybrid LLM + rules (`claw/scoring/rules.py`):
- **LLM (Sonnet 4.6)**: skill_match (0-35), preference (0-20), internship_suitability (0-20) + reasoning. Semantic matching — e.g. "multi-agent orchestration" matches "LangGraph".
- **Rules**: freshness (0-10), ease (0-10), referral (0-5). Deterministic, no LLM needed.
- **Fallback**: on LLM failure, falls back to pure rule-based scoring (fuzzy skill match + keyword checks).
- `score_job()` is **async** — callers must `await`.

## LLM Routing

| Task | Model | Provider |
|------|-------|----------|
| orchestrate | claude-opus-4-7 | Anthropic |
| score_reason | claude-haiku-4-5-20251001 | Anthropic |
| extract | gpt-5.4-nano | OpenAI |
| summary, bullets, outreach | gpt-5.4-mini | OpenAI |

Override any model via `MODEL_<TASK>` env vars (e.g. `MODEL_EXTRACT=gpt-5.4-mini`).

## Module Boundaries

Each subsystem is a self-contained package with typed interfaces — designed for eventual A2A promotion:
- `claw/ingest/` — fetch + extract + de-dup
- `claw/scoring/` — hybrid scoring (LLM semantic + rule-based mechanical) + fallback
- `claw/generation/` — summary, resume bullets, outreach drafts
- `claw/tracker/` — workflow transitions, event logging
- `claw/notify/` — Telegram handlers, callbacks, formatting
- `claw/scheduler/` — APScheduler jobs

## Week 3 Feature Notes

### YC/HN Scraping
- Runs at 09:30, 14:00, 20:00 local time automatically.
- Filters out senior/staff/director titles before fetching individual URLs.
- Requires `YC_INGEST_ENABLED=true` (default) in `.env`.
- New jobs above `YC_SCORE_NOTIFY_THRESHOLD` (default 40) trigger a Telegram notification.

### Gmail Integration
- Set `GMAIL_ENABLED=true` + run `python -m claw.ingest.gmail auth` once to authorize.
- Requires `pip install -e ".[gmail]"` for Google API packages.
- Scans unread messages in the `Recruiters` Gmail label (create + assign manually).
- Extracts Greenhouse/Lever/Ashby/Workable/Rippling/Breezy ATS URLs; skips emails with senior signals in subject.
- Marks processed emails as read to avoid re-processing.

### Nightly Backup
- `backups/YYYYMMDD.db` created at 02:00 local time via `sqlite3.Connection.backup()`.
- Last `BACKUP_KEEP_DAYS` (default 7) retained; older files auto-pruned.

### Submission Lifecycle (post-apply)
- `update_submission_status()` in `tracker/service.py` enforces `VALID_SUBMISSION_TRANSITIONS`.
- `/status <job_id> <new_status>` updates via command; inline buttons appear on submission cards.
- `follow_up_due` advances +7d on `followup_1_sent`/`followup_2_sent`; cleared on terminal statuses.

### `/ingest_html`
- Paste a job description text (or reply to one); bypasses URL fetch entirely.
- Useful for Wellfound/LinkedIn copy-paste or login-gated boards.

## Gotchas

- `score_job()` is async. The LLM `complete` import is inside the function body — mock `claw.llm.complete` (not `claw.scoring.rules.complete`) in tests.
- Tests use `SimpleNamespace` instead of ORM models for scoring fixtures — duck typing, no SQLAlchemy session needed.
- `run_polling()` creates its own event loop. Inside `asyncio.run()`, use the manual lifecycle: `async with app: await app.start(); await app.updater.start_polling()`.
- `.env` is required — copy from `.env.example` and fill in real tokens/keys before running.
- `ingest_html` uses a synthetic `pasted-html/<fingerprint>` URL as canonical link — these jobs won't de-dup against real URLs but will soft-dedup against other pastes of the same role.
