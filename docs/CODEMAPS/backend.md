<!-- Generated: 2026-04-24 | Files scanned: 42 | Token estimate: ~800 -->

# Backend — Telegram Commands & Callbacks

## Commands

| Command | Handler | Flow |
|---------|---------|------|
| `/start` | `start()` | Seed UserProfile from YAML (if no DB row), else welcome back |
| `/help` | `help_command()` | Return HELP_TEXT markdown |
| `/ingest <url>` | `ingest_command()` | fetch+extract → dedup → score → store → show card |
| `/ingest_html <text>` | `ingest_html_command()` | Parse pasted HTML content → extract → dedup → score → store |
| `/top [n]` | `top_command()` | Top n shortlisted jobs (no Submission, not snoozed), sorted by Score.total desc |
| `/list [stage]` | `list_command()` | Jobs at given stage (default: discovered), or by SubmissionStatus |
| `/restore <id>` | `restore_command()` | Transition job back to discovered |
| `/pack <id>` | `pack_command()` | Generate summary+bullets+outreach → transition to materials_ready |
| `/apply <id>` | `apply_command()` | Confirm-gated Submission creation (requires materials_ready) |
| `/status <id> <status>` | `status_command()` | Update submission status via VALID_SUBMISSION_TRANSITIONS |
| `/followups` | `followups_command()` | List overdue follow-ups (follow_up_due ≤ now, status=submitted) |
| `/digest` | `digest_command()` | Daily summary: top 3 shortlisted + follow-up count |
| `/profile` | `profile_command()` | Show profile card |
| `/profile set k=v` | `profile_command()` | Update profile field |
| `/profile reseed` | `profile_command()` | Confirm-gated YAML re-read via PendingAction |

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

## LLM Routing

| Task | Default Model | Fallback |
|------|--------------|----------|
| orchestrate | claude-opus-4-7 | claude-haiku-4-5-20251001 |
| score_reason | claude-sonnet-4-6 | claude-haiku-4-5-20251001 |
| extract | gpt-5.4-nano | gpt-5.4-nano |
| summary, bullets, outreach | gpt-5.4-mini | gpt-5.4-nano |
