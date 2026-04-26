import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select

from claw.db import get_session, retry_on_lock
from claw.ingest.url import _dedupe_fingerprint, _link_hash, canonicalize_url
from claw.models import (
    ActionType,
    EventLog,
    Job,
    JobStage,
    JobWorkflow,
    PendingAction,
    Submission,
    SubmissionStatus,
    UserProfile,
)
from claw.schemas import SubmissionNoteEntry, parse_submission_notes
from claw.time_utils import ensure_utc, utc_now
from claw.tracing import model_summary, traceable

logger = logging.getLogger(__name__)

# Maps current stage → valid target stages.
# skipped→discovered is the only permitted backwards path (explicit restore).
VALID_TRANSITIONS: dict[str, set[str]] = {
    "discovered": {"shortlisted", "skipped", "archived"},
    "shortlisted": {"materials_ready", "skipped", "archived"},
    "materials_ready": {"archived"},
    "skipped": {"discovered"},  # restore only
    "archived": set(),  # terminal
}

# Post-submit status machine: covers the full interview lifecycle.
VALID_SUBMISSION_TRANSITIONS: dict[str, set[str]] = {
    "submitted": {"waiting_reply", "followup_1_sent", "interviewing", "rejected"},
    "waiting_reply": {"followup_1_sent", "interviewing", "rejected"},
    "followup_1_sent": {"followup_2_sent", "interviewing", "rejected"},
    "followup_2_sent": {"interviewing", "rejected"},
    "interviewing": {"offer", "rejected"},
    "offer": {"accepted", "declined"},
    "rejected": set(),
    "accepted": set(),
    "declined": set(),
}

PENDING_ACTION_TTL_HOURS = 24
EDITABLE_JOB_FIELDS = {
    "company",
    "title",
    "location",
    "description",
    "internship_flag",
    "posted_date",
    "link",
}


def _trace_transition_inputs(inputs: dict[str, object]) -> dict[str, object]:
    new_stage = inputs.get("new_stage")
    return {
        "job_id": inputs.get("job_id"),
        "new_stage": getattr(new_stage, "value", new_stage),
        "reason": inputs.get("reason"),
    }


def _trace_status_inputs(inputs: dict[str, object]) -> dict[str, object]:
    new_status = inputs.get("new_status")
    return {
        "job_id": inputs.get("job_id"),
        "new_status": getattr(new_status, "value", new_status),
    }


def _trace_payload_inputs(inputs: dict[str, object]) -> dict[str, object]:
    payload = inputs.get("payload")
    return {
        "action_type": getattr(inputs.get("action_type"), "value", inputs.get("action_type")),
        "payload_keys": sorted(payload) if isinstance(payload, dict) else [],
        "callback_action": payload.get("callback_action") if isinstance(payload, dict) else None,
        "job_id": payload.get("job_id") if isinstance(payload, dict) else None,
    }


def _trace_model_output(output: object) -> dict[str, object]:
    return model_summary(output)


def _safe_job_edit_value(field: str, value) -> str | bool | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if field == "description":
        return f"{len(value)} chars" if isinstance(value, str) else None
    return value


@traceable(
    run_type="tool",
    name="tracker.transition_stage",
    process_inputs=_trace_transition_inputs,
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def transition_stage(job_id: str, new_stage: JobStage, *, reason: str = "") -> JobWorkflow:
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            raise ValueError(f"No JobWorkflow for job_id={job_id}")

        now = utc_now()
        current = wf.stage.value if hasattr(wf.stage, "value") else str(wf.stage)
        allowed = VALID_TRANSITIONS.get(current, set())
        target = new_stage.value if hasattr(new_stage, "value") else str(new_stage)
        if target not in allowed:
            raise ValueError(
                f"Invalid stage transition: {current!r} → {target!r}. "
                f"Allowed from {current!r}: {sorted(allowed) or 'none (terminal)'}"
            )
        wf.stage = new_stage
        if new_stage == JobStage.shortlisted:
            wf.shortlisted_at = now
        elif new_stage == JobStage.materials_ready:
            wf.materials_ready_at = now
        elif new_stage == JobStage.skipped:
            wf.skipped_reason = reason

        log = EventLog(
            action=f"stage_transition:{new_stage}",
            job_id=job_id,
            approved_by_user=True,
            outcome="success",
        )
        session.add(log)
        return wf


@traceable(
    run_type="tool",
    name="tracker.snooze_job",
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def snooze_job(job_id: str, days: int = 3) -> JobWorkflow:
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            raise ValueError(f"No JobWorkflow for job_id={job_id}")
        now = utc_now()
        wf.snoozed_until = now + timedelta(days=days)
        wf.last_snoozed_at = now
        log = EventLog(action=f"snooze:{days}d", job_id=job_id, approved_by_user=True)
        session.add(log)
        return wf


@traceable(
    run_type="tool",
    name="tracker.unsnooze_job",
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def unsnooze_job(job_id: str) -> JobWorkflow:
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            raise ValueError(f"No JobWorkflow for job_id={job_id}")
        wf.snoozed_until = None
        wf.last_snoozed_at = None
        log = EventLog(action="unsnooze", job_id=job_id, approved_by_user=True, outcome="success")
        session.add(log)
        return wf


@traceable(
    run_type="tool",
    name="tracker.create_submission",
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def create_submission(job_id: str, follow_up_days: int = 6) -> Submission:
    async with get_session() as session:
        existing = await session.scalar(select(Submission).where(Submission.job_id == job_id))
        if existing is not None:
            return existing
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            raise ValueError(f"No JobWorkflow for job_id={job_id}")
        current = wf.stage.value if hasattr(wf.stage, "value") else str(wf.stage)
        if current != JobStage.materials_ready.value:
            raise ValueError(
                "Cannot mark applied until the job is at 'materials_ready'. "
                "Generate the pack first."
            )
        now = utc_now()
        sub = Submission(
            job_id=job_id,
            status=SubmissionStatus.submitted,
            applied_at=now,
            follow_up_due=now + timedelta(days=follow_up_days),
            last_action_at=now,
        )
        session.add(sub)
        await session.flush()
        log = EventLog(action="submission_created", job_id=job_id, approved_by_user=True)
        session.add(log)
        return sub


@traceable(
    run_type="tool",
    name="tracker.create_pending_action",
    process_inputs=_trace_payload_inputs,
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def create_pending_action(action_type: ActionType, payload: dict) -> PendingAction:
    async with get_session() as session:
        now = utc_now()
        await session.execute(
            delete(PendingAction).where(
                or_(
                    PendingAction.expires_at <= now,
                    PendingAction.resolved_at.is_not(None),
                )
            )
        )
        action = PendingAction(
            action_type=action_type,
            payload=payload,
            expires_at=now + timedelta(hours=PENDING_ACTION_TTL_HOURS),
        )
        session.add(action)
        await session.flush()
        return action


@traceable(
    run_type="tool",
    name="tracker.resolve_pending_action",
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def resolve_pending_action(action_id: str, outcome: str) -> PendingAction | None:
    async with get_session() as session:
        action = await session.scalar(select(PendingAction).where(PendingAction.id == action_id))
        if action is None:
            return None
        expires_at = ensure_utc(action.expires_at)
        if expires_at is not None and expires_at < utc_now():
            await session.delete(action)
            return None  # expired
        if action.resolved_at is not None:
            await session.delete(action)
            return None
        action.resolved_at = utc_now()
        action.outcome = outcome
        await session.flush()
        await session.delete(action)
        return action


@traceable(
    run_type="tool",
    name="tracker.update_submission_status",
    process_inputs=_trace_status_inputs,
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def update_submission_status(job_id: str, new_status: SubmissionStatus) -> Submission:
    async with get_session() as session:
        sub = await session.scalar(select(Submission).where(Submission.job_id == job_id))
        if sub is None:
            raise ValueError(f"No Submission for job_id={job_id}")

        current = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
        allowed = VALID_SUBMISSION_TRANSITIONS.get(current, set())
        target = new_status.value if hasattr(new_status, "value") else str(new_status)
        if target not in allowed:
            raise ValueError(
                f"Invalid status transition: {current!r} → {target!r}. "
                f"Allowed from {current!r}: {sorted(allowed) or 'none (terminal)'}"
            )

        now = utc_now()
        sub.status = new_status
        sub.last_action_at = now

        # Advance the follow-up deadline on each follow-up step; clear it on terminal states.
        if new_status in {SubmissionStatus.followup_1_sent, SubmissionStatus.followup_2_sent}:
            sub.follow_up_due = now + timedelta(days=7)
        elif target in {"interviewing", "offer", "rejected", "accepted", "declined"}:
            sub.follow_up_due = None

        log = EventLog(
            action=f"submission_status:{target}",
            job_id=job_id,
            approved_by_user=True,
            outcome="success",
        )
        session.add(log)
        return sub


@traceable(
    run_type="tool",
    name="tracker.append_submission_note",
    process_inputs=lambda inputs: {
        "job_id": inputs.get("job_id"),
        "text_chars": len(inputs.get("text") or ""),
    },
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def append_submission_note(job_id: str, text: str) -> Submission:
    async with get_session() as session:
        sub = await session.scalar(select(Submission).where(Submission.job_id == job_id))
        if sub is None:
            raise ValueError(f"No Submission for job_id={job_id}")

        notes = parse_submission_notes(sub.notes)
        notes.append(SubmissionNoteEntry(created_at=utc_now().isoformat(), text=text))
        sub.notes = json.dumps([note.model_dump() for note in notes])
        sub.last_action_at = utc_now()

        session.add(
            EventLog(
                action="submission_note_added",
                job_id=job_id,
                approved_by_user=True,
                outcome="success",
                details={"text_preview": text[:120]},
            )
        )
        return sub


@traceable(
    run_type="tool",
    name="tracker.update_job_field",
    process_inputs=lambda inputs: {
        "job_id": inputs.get("job_id"),
        "field": inputs.get("field"),
        "value_type": type(inputs.get("value")).__name__,
    },
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def update_job_field(job_id: str, field: str, value) -> Job:
    if field not in EDITABLE_JOB_FIELDS:
        raise ValueError(
            f"Field '{field}' is not editable. Allowed: {sorted(EDITABLE_JOB_FIELDS)}"
        )

    async with get_session() as session:
        job = await session.get(Job, job_id)
        if job is None:
            raise ValueError(f"Job not found: {job_id}")

        current_value = getattr(job, field)

        if field == "link":
            normalized_link = canonicalize_url(str(value))
            link_hash = _link_hash(normalized_link)
            conflict = await session.scalar(
                select(Job).where(Job.canonical_link_hash == link_hash, Job.id != job_id)
            )
            if conflict is not None:
                raise ValueError(
                    "Edit rejected: this link already belongs to "
                    f"{conflict.company} — {conflict.title} ({conflict.id[:8]}…)."
                )
            job.link = normalized_link
            job.canonical_link_hash = link_hash
        elif field in {"company", "title", "location"}:
            company = str(value) if field == "company" else job.company
            title = str(value) if field == "title" else job.title
            location = str(value) if field == "location" else job.location
            fingerprint = _dedupe_fingerprint(company, title, location)
            conflict = await session.scalar(
                select(Job).where(Job.dedupe_fingerprint == fingerprint, Job.id != job_id)
            )
            if conflict is not None:
                raise ValueError(
                    "Edit rejected: this company/title/location combination would duplicate "
                    f"{conflict.company} — {conflict.title} ({conflict.id[:8]}…)."
                )
            setattr(job, field, str(value))
            job.dedupe_fingerprint = fingerprint
        else:
            setattr(job, field, value)

        changed_value = getattr(job, field)
        session.add(
            EventLog(
                action="job_edited",
                job_id=job_id,
                approved_by_user=True,
                outcome="success",
                details={
                    "field": field,
                    "old": _safe_job_edit_value(field, current_value),
                    "new": _safe_job_edit_value(field, changed_value),
                },
            )
        )
        return job


def _validate_scraper_updates(updates: dict[str, object]) -> dict[str, object]:
    from claw.ingest.scrapers.base import ScraperConfig

    valid_keys = set(ScraperConfig.__dataclass_fields__.keys())
    unknown = set(updates.keys()) - valid_keys
    if unknown:
        raise ValueError(f"unknown key(s): {sorted(unknown)}. Valid: {sorted(valid_keys)}")

    validated: dict[str, object] = {}
    for key, value in updates.items():
        if key in {"query", "location"}:
            if not isinstance(value, str):
                raise ValueError(f"{key} must be a string")
            validated[key] = value
        elif key in {"results_per_site", "yc_batch_size", "jobspy_hours_old", "jobspy_max_pages"}:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} must be an integer")
            validated[key] = value
        elif key == "score_threshold":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("score_threshold must be a number")
            validated[key] = float(value)
        else:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
            validated[key] = value

    return validated


@traceable(
    run_type="tool",
    name="tracker.update_scraper_config",
    process_inputs=lambda inputs: {
        "keys": sorted(inputs.get("updates", {}))
        if isinstance(inputs.get("updates"), dict)
        else []
    },
    process_outputs=_trace_model_output,
)
@retry_on_lock()
async def update_scraper_config(updates: dict) -> UserProfile:
    from claw.ingest.scrapers.base import ScraperConfig

    validated_updates = _validate_scraper_updates(updates)

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        if profile is None:
            raise ValueError("No UserProfile found. Run /start first.")
        current = ScraperConfig.merged_for_profile(profile).to_dict()
        current.update(validated_updates)
        profile.scraper_config = current
        return profile


@traceable(
    run_type="tool",
    name="tracker.log_event",
    process_inputs=lambda inputs: {
        "action": inputs.get("action"),
        "job_id": inputs.get("job_id"),
        "detail_keys": sorted(inputs.get("details", {}))
        if isinstance(inputs.get("details"), dict)
        else [],
    },
    process_outputs=lambda _output: {},
)
@retry_on_lock()
async def log_event(action: str, *, job_id: str | None = None, details: dict | None = None):
    async with get_session() as session:
        log = EventLog(
            action=action,
            job_id=job_id,
            approved_by_user=False,
            details=details or {},
        )
        session.add(log)
