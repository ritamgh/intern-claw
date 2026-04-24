<!-- Generated: 2026-04-24 | Files scanned: 48 | Token estimate: ~850 -->

# Backend — Telegram Commands & Callbacks

## Commands (19 total)

| Command | Handler | Flow |
|---------|---------|------|
| `/start` | `start()` | Seed UserProfile from YAML (if no DB row), else welcome back |
| `/help` | `help_command()` | Return HELP_TEXT markdown |
| `/ingest <url>` | `ingest_command()` | fetch+extract → dedup → score → store → show card |
| `/ingest_html <text>` | `ingest_html_command()` | Parse pasted HTML content → extract → dedup → score → store |
| `/top [n]` | `top_command()` | Top n shortlisted jobs (no Submission, not snoozed), sorted by Score.total desc |
| `/list [stage]` | `list_command()` | Jobs at given stage (default: discovered), or by SubmissionStatus |
| `/job <id>` | `job_command()` | Show detailed job card (fetch from DB by id) |
| `/restore <id>` | `restore_command()` | Transition job back to discovered |
| `/pack <id>` | `pack_command()` | Generate summary+bullets+outreach → transition to materials_ready |
| `/apply <id>` | `apply_command()` | Confirm-gated Submission creation (requires materials_ready) |
| `/note <id> <text>` | `note_command()` | Add/append note to job's submission notes (SubmissionNoteEntry list) |
| `/edit <id> <field> <value>` | `edit_command()` | Mutate EDITABLE_JOB_FIELDS (title, location, description_snippet) |
| `/status <id> <status>` | `status_command()` | Update submission status via VALID_SUBMISSION_TRANSITIONS |
| `/followups` | `followups_command()` | List overdue follow-ups (follow_up_due ≤ now, status in FOLLOWUP_PENDING_STATUSES) |
| `/digest` | `digest_command()` | Daily summary: top 3 shortlisted + follow-up count |
| `/snoozed` | `snoozed_command()` | List snoozed jobs (where snoozed_until > now) |
| `/unsnooze <id>` | `unsnooze_command()` | Clear snoozed_until, return job to discovered |
| `/profile` | `profile_command()` | Show profile card / set field / reseed YAML |
| `/scrapers` | `scrapers_command()` | List active platform scrapers (LinkedIn, Indeed, Glassdoor, Naukri) and their enable/disable status |

## Callback Dispatch

Two dispatch paths in `dispatch_callback()`:

**Primary path (PendingAction-first):** `callback_data` = bare UUID → resolve PendingAction → `_dispatch_pending()`. Actions stored in `payload["callback_action"]`.

**Legacy path:** `callback_data` = `{action}:{payload}` format → `_dispatch_legacy()` (backward compat for old cards).

```
dispatch_callback()
  ├── UUID (no colon) → resolve_pending_action() → _dispatch_pending()
  │     ├── restore       → transition_stage(discovered)
  │     ├── shortlist     → transition_stage(shortlisted)
  │     ├── skip          → transition_stage(skipped)
  │     ├── pack          → _handle_pack() [generate + transition materials_ready]
  │     ├── apply_prompt  → _show_apply_prompt() [stage gate + new PendingAction]
  │     ├── apply_confirm → _confirm_apply() → create_submission()
  │     ├── snooze        → snooze_job()
  │     ├── unsnooze      → unsnooze_job() [clear snoozed_until]
  │     └── reseed_confirm→ overwrite UserProfile from YAML
  │
  └── action:payload → _dispatch_legacy()
      └── sub_status:<job_id>:<new_status> → update_submission_status()
```

Inline keyboards built by `_job_keyboard(job_id, stage)` — stage-aware, async, embeds PendingAction IDs.
Submission cards use `_submission_keyboard()` with status action buttons.

## Scoring Pipeline

```
ingest_command()
  → ingest_url(url)                    # fetch + extract + dedup
  → await score_job(job, profile)      # async hybrid scoring
      ├── LLM (Sonnet 4.6): skill_match (0-35), preference (0-20), internship_suitability (0-20)
      └── Rules: freshness (0-10), ease (0-10), referral (0-5)
  → Score row persisted
  → job_card() rendered
```

## Pack Generation Pipeline

```
pack_command() / _handle_pack()
  → asyncio.gather(generate_summary, generate_bullets, generate_outreach)
  → transition_stage(materials_ready) [raises ValueError if not shortlisted]
  → wf.notes = json.dumps(bullets)
  → pack_card() rendered with apply/snooze buttons
```

## LLM Routing (provider-aware fallback)

| Task | Default Model | Fallback Strategy |
|------|--------------|----------|
| orchestrate | claude-opus-4-7 | claude-haiku-4-5-20251001 |
| score_reason | claude-sonnet-4-6 | claude-haiku-4-5-20251001 |
| extract | gpt-5.4-nano | gpt-5.4-mini (if nano specified) else gpt-5.4-nano |
| summary, bullets, outreach | gpt-5.4-mini | gpt-5.4-nano |
