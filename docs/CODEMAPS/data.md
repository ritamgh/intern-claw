<!-- Generated: 2026-04-25 | Files scanned: 61 | Token estimate: ~950 -->

# Data Model

7 tables in SQLite. Two lifecycle tracks: pre-submit (JobWorkflow) and post-submit (Submission).

```
UserProfile (1 row)
    │
    ▼
Job ──1:1──► Score
 │
 ├──1:1──► JobWorkflow     (pre-submit pipeline)
 │              │  stage: discovered → shortlisted → materials_ready → archived
 │              │          ↘ skipped → discovered (restore only)
 │              │          ↘ not_scored (scraper score failure — no exit transitions)
 │              │          archived is terminal
 │              ├── shortlisted_at, materials_ready_at (timestamps set by transition_stage)
 │              ├── snoozed_until (suppression only — does NOT change stage; cleared by unsnooze_job)
 │              ├── notes (JSON: GeneratedPack or SubmissionNoteEntry list)
 │              ├── skipped_reason (set on skip: "user_skip", "score_below_threshold:...", "duplicate_scraper_fingerprint:...")
 │              ├── editable fields: title, location, description_snippet (mutated via /edit)
 │              └── source tracks origin: 'url', 'yc', 'platform', 'gmail', 'html', 'naukri'
 │                  source_metadata may include: scraper_signals, alternate_urls, original_ref
 │
 └──1:1──► Submission      (post-submit lifecycle)
         ├── status: submitted → waiting_reply → followup_1_sent → followup_2_sent
         │           → interviewing → offer → accepted/declined
         │           ↘ rejected (from any status except terminal)
         ├── follow_up_due, last_action_at
         └── tailored_bullets_snapshot (JSON copy at apply time)

PendingAction  (ephemeral, 24h TTL — UUID = Telegram callback_data)
EventLog       (append-only audit trail)
```

## Enums

| Enum | Values |
|------|--------|
| `JobStage` | discovered, shortlisted, materials_ready, skipped, **not_scored**, archived |
| `SubmissionStatus` | submitted, waiting_reply, followup_1_sent, followup_2_sent, interviewing, offer, rejected, accepted, declined |
| `ActionType` | shortlist_job, skip_job, restore_job, archive_job, generate_pack, mark_applied, send_outreach, schedule_follow_up, snooze_job, unsnooze_job, reseed_profile |
| `ParseStatus` | ok, error, pending |

## Constants

| Constant | Location | Meaning |
|----------|----------|---------|
| `VALID_TRANSITIONS` | `claw.tracker.service` | Maps JobStage to allowed next stages |
| `VALID_SUBMISSION_TRANSITIONS` | `claw.tracker.service` | Maps SubmissionStatus to allowed next statuses |
| `FOLLOWUP_PENDING_STATUSES` | `claw.models` | Statuses eligible for follow-up reminders: (submitted, waiting_reply, followup_1_sent, followup_2_sent) |
| `EDITABLE_JOB_FIELDS` | `claw.tracker.service` | Set of Job fields mutable via `/edit` |

## Valid Stage Transitions (enforced in transition_stage)

```python
VALID_TRANSITIONS = {
    "discovered":      {"shortlisted", "skipped", "archived"},
    "shortlisted":     {"materials_ready", "skipped", "archived"},
    "materials_ready": {"archived"},
    "skipped":         {"discovered"},   # restore only
    "not_scored":      set(),            # scraper score failure — no exit (re-ingest replaces)
    "archived":        set(),            # terminal
}
```

## Valid Submission Status Transitions (enforced in update_submission_status)

```python
VALID_SUBMISSION_TRANSITIONS = {
    "submitted":       {"waiting_reply", "followup_1_sent", "interviewing", "rejected"},
    "waiting_reply":   {"followup_1_sent", "interviewing", "rejected"},
    "followup_1_sent": {"followup_2_sent", "interviewing", "rejected"},
    "followup_2_sent": {"interviewing", "rejected"},
    "interviewing":    {"offer", "rejected"},
    "offer":           {"accepted", "declined"},
    "rejected":        set(),            # terminal
    "accepted":        set(),            # terminal
    "declined":        set(),            # terminal
}
```

## Dedup Improvements

- `canonicalize_url()` strips `www.` prefix + host-specific tracking params (e.g. `position` for LinkedIn)
- `_dedupe_fingerprint()` normalizes locations: "remote" collapses, city aliases (bengaluru→bangalore), strips state/province names

## Key Invariants

1. `JobWorkflow.stage` is mutated only via `transition_stage()` — never written directly
2. `Submission.status` is mutated only via `update_submission_status()` — never written directly
3. `Submission` is created only by `create_submission()` which validates `stage == materials_ready`
4. `snoozed_until` suppresses from `/top`, digests, reminders — stage stays unchanged; cleared by `unsnooze_job()`
5. Job fields outside `EDITABLE_JOB_FIELDS` are immutable after creation
6. PendingAction UUID = Telegram `callback_data`, 24h TTL; resolved exactly once
7. Hard dedup on `canonical_link_hash` (unique); soft dedup on `dedupe_fingerprint` + freshness window (60d)
8. Error-status Job rows are deleted on re-ingest (retry semantics)
9. UserProfile YAML is one-time seed — DB row authoritative after `/start`
10. Scraper-sourced jobs below score threshold are auto-skipped via `qualify_scraped_job()` or `_suppress_discovered_scraper_noise()`

## Migration

`migrations/versions/001_baseline.py` — initial schema. Run via `make migrate` (alembic).
`migrations/versions/002_scraper_config.py` — adds scraper_config to UserProfile.
