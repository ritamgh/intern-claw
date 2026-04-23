<!-- Generated: 2026-04-24 | Files scanned: 42 | Token estimate: ~850 -->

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
 │              │          archived is terminal
 │              ├── shortlisted_at, materials_ready_at (timestamps set by transition_stage)
 │              ├── snoozed_until (suppression only — does NOT change stage)
 │              └── notes (JSON: tailored bullets snapshot pre-apply)
 │
 └──1:1──► Submission      (post-submit lifecycle)
         ├── status: submitted → waiting_reply → followup_1_sent → followup_2_sent
         │           → interviewing → offer → accepted/declined
         │           ↘ rejected (from submitted, waiting_reply, followup_*_sent, interviewing)
         ├── follow_up_due, last_action_at
         └── tailored_bullets_snapshot (JSON copy at apply time)

PendingAction  (ephemeral, 24h TTL — UUID = Telegram callback_data)
EventLog       (append-only audit trail)
```

## Enums

| Enum | Values |
|------|--------|
| `JobStage` | discovered, shortlisted, materials_ready, skipped, archived |
| `SubmissionStatus` | submitted, waiting_reply, followup_1_sent, followup_2_sent, interviewing, offer, rejected, accepted, declined |
| `ActionType` | shortlist_job, skip_job, generate_pack, mark_applied, send_outreach, schedule_follow_up, snooze_job, reseed_profile |
| `ParseStatus` | ok, error, pending |

## Valid Stage Transitions (enforced in transition_stage)

```python
VALID_TRANSITIONS = {
    "discovered":      {"shortlisted", "skipped", "archived"},
    "shortlisted":     {"materials_ready", "skipped", "archived"},
    "materials_ready": {"archived"},
    "skipped":         {"discovered"},   # restore only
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

## Key Invariants

1. `JobWorkflow.stage` is mutated only via `transition_stage()` — never written directly
2. `Submission.status` is mutated only via `update_submission_status()` — never written directly
3. `Submission` is created only by `create_submission()` which validates `stage == materials_ready`
4. `snoozed_until` suppresses from `/top`, digests, reminders — stage stays unchanged
5. PendingAction UUID = Telegram `callback_data`, 24h TTL; resolved exactly once
6. Hard dedup on `canonical_link_hash` (unique); soft dedup on `dedupe_fingerprint` + freshness window (60d)
7. Error-status Job rows are deleted on re-ingest (retry semantics)
8. UserProfile YAML is one-time seed — DB row authoritative after `/start`
9. `source` field tracks origin: 'url', 'yc', 'gmail', 'html'

## Migration

`migrations/versions/001_baseline.py` — initial schema. Run via `make migrate` (alembic).
