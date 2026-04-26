<!-- Generated: 2026-04-26 | Files scanned: 51 | Token estimate: ~1000 -->

# Backend — Telegram Commands, Callbacks, Scrapers & Qualification

## Commands (19 total)

| Command | Handler File | Flow |
|---------|-------------|------|
| `/start` | commands_profile.py | Seed UserProfile from YAML (if no DB row), else welcome back |
| `/help` | commands_profile.py | Return HELP_TEXT markdown |
| `/ingest <url>` | commands_ingest.py | fetch+extract → dedup → score → store → show card |
| `/ingest_html <text>` | commands_ingest.py | Parse pasted HTML/text → extract → dedup → score → store |
| `/top [n]` | commands_jobs.py | Top n shortlisted jobs (no Submission, not snoozed), sorted by Score.total desc |
| `/list [stage]` | commands_jobs.py | Show filter keyboard, then results by stage or SubmissionStatus |
| `/job <id\|query>` | commands_jobs.py | Show job card — exact ID → substring → fuzzy (3-tier lookup) |
| `/restore <id>` | commands_jobs.py | Transition job back to discovered |
| `/pack <id>` | commands_pack.py | Generate summary+bullets+outreach → transition to materials_ready |
| `/apply <id>` | commands_pack.py | Confirm-gated Submission creation (requires materials_ready) |
| `/note <id> <text>` | commands_jobs.py | Append note to submission (SubmissionNoteEntry list) |
| `/edit <id> <f> <v>` | commands_jobs.py | Mutate EDITABLE_JOB_FIELDS |
| `/status <id> <s>` | commands_jobs.py | Update submission status via VALID_SUBMISSION_TRANSITIONS |
| `/followups` | commands_digest.py | List overdue follow-ups |
| `/digest` | commands_digest.py | Daily summary: top 3 shortlisted + follow-up count |
| `/snoozed` | commands_jobs.py | List snoozed jobs |
| `/unsnooze <id>` | commands_jobs.py | Clear snoozed_until |
| `/profile` | commands_profile.py | Show profile / set field / reseed YAML |
| `/scrapers` | commands_scrapers.py | Show/config/run scrapers with stats |

## Handler Wrappers (`claw/notify/telegram_app.py`)

All 19 commands wrapped in `_logged_command(name, handler)` — logs start/done/failed + elapsed_ms.
All callbacks wrapped in `_logged_callback(dispatch_callback)` — logs start/done/failed + action + elapsed_ms.
Global error handler `_log_error` logs unhandled exceptions with traceback.

## Dependency Injection (`claw/notify/_compat.py`)

Functions like `get_session()`, `transition_stage()`, `create_pending_action()` return the real implementation by default, but check `claw.notify.handlers` module attributes first — allowing tests to inject mocks via the handlers facade.

## Callback Dispatch

```
dispatch_callback()
  ├── UUID (no colon) → resolve_pending_action() → _dispatch_pending()
  │     ├── shortlist, skip, restore, archive → transition_stage()
  │     ├── pack → _handle_pack() [generate + transition materials_ready]
  │     ├── apply_prompt → _show_apply_prompt() [stage gate + new PendingAction]
  │     ├── apply_confirm → _confirm_apply() → create_submission()
  │     ├── snooze / unsnooze → snooze_job() / unsnooze_job()
  │     ├── draft_outreach → _dispatch_outreach() [followup or thankyou]
  │     └── reseed_confirm → overwrite UserProfile from YAML
  │
  └── action:payload → _dispatch_legacy()
      ├── list_filter:<stage> → _send_list_results() + updated keyboard
      └── sub_status:<job_id>:<new_status> → update_submission_status()
```

Stale/invalid callback queries handled gracefully (logged, not raised).

## Scraper Architecture

```
scrape_all_platforms(config, profile=profile)
  ├── scrape_yc_jobs(batch, profile, score_threshold, stats)
  ├── scrape_jobspy(config, profile, stats)         ← paginated, batch dedup
  └── scrape_naukri(config, profile, stats)          ← multi-term (up to 6)
  └── asyncio.gather — all run concurrently

Each scraper calls qualify_scraped_job(job, is_new, site, profile, threshold, stats):
  1. Dedup check → stats.inc("duplicates") if not new
  2. Pre-score filter: blank company/title → delete row → stats.inc("pre_filtered")
  3. Signal detection: senior/manager in title → tag source_metadata → stats.inc("signaled")
  4. score_job() → if fails: stage=not_scored → stats.inc("not_scored")
  5. Score below threshold → stage=skipped → stats.inc("skipped_low_score")
  6. Score above threshold → stats.inc("accepted") → count toward site limit

Scored jobs with existing scores: re-use if above threshold (no re-score).
Scraper run notification includes detailed breakdown (accepted, duplicates, pre-filtered, not scored, signaled, low-score removed).
```

## Scraper Noise Cleanup (`_suppress_discovered_scraper_noise`)

Runs after every scraper ingest. Moves scraper-sourced `discovered` jobs:
- Score below threshold → `stage=skipped`
- Same `dedupe_fingerprint` → keep highest-scored, skip duplicates

## Scoring Pipeline

```
ingest_command() or qualify_scraped_job()
  → score_job(job, profile)                      # async hybrid, @traceable
      ├── LLM (Haiku 4.5): skill_match (0-35), preference (0-20), internship_suitability (0-20)
      │   Scraper caution signals injected as evidence for internship_suitability
      ├── Fuzzy fallback: fuzzy_match_skills() (RapidFuzz token_set_ratio, threshold 75)
      └── Rules: freshness (0-10), ease (0-10), referral (0-5)
  → Score row persisted (or updated if existing)

Score explanation (on demand):
  → explain_score(breakdown, company, title, location)
      → LLM generates 2-sentence natural-language explanation of score
```

## Scoring Submodules

| File | Purpose |
|------|---------|
| `claw/scoring/rules.py` | `score_job()` — hybrid LLM+rules with rule fallbacks, @traceable |
| `claw/scoring/skills.py` | `fuzzy_match_skills()` — RapidFuzz token_set_ratio overlap (threshold 75) |
| `claw/scoring/explain.py` | `explain_score()` — 2-sentence score explanation via LLM |

## Pack Generation Pipeline

```
pack_command() / _handle_pack()
  → asyncio.gather(generate_summary, generate_bullets, generate_outreach)
  → transition_stage(materials_ready)
  → wf.notes = pack JSON
  → pack_card() rendered with apply/snooze buttons
```

## LLM Routing (provider-aware fallback)

| Task | Default Model | Fallback |
|------|--------------|----------|
| orchestrate | claude-opus-4-7 | claude-haiku-4-5-20251001 |
| score_reason | claude-haiku-4-5-20251001 | same model (no fallback) |
| extract | gpt-5.4-nano | gpt-5.4-mini |
| summary, bullets, outreach | gpt-5.4-mini | gpt-5.4-nano |

## Tracing (`claw/tracing.py`)

- `@traceable` wraps LangSmith's traceable with no-op fallback when `LANGSMITH_TRACING != true`
- `configure_langsmith()` populates env vars from settings; called lazily from `claw/llm.py`
- `compact_text(value, limit=500)` truncates large strings for trace payloads
- `model_summary(value)` extracts `{type, id, job_id, company, title}` from ORM objects
- Applied to: `score_job()`, `_complete_traced()` — traces inputs/outputs automatically
