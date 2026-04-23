import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from claw.db import get_session, retry_on_lock
from claw.models import (
    ActionType,
    EventLog,
    JobStage,
    JobWorkflow,
    PendingAction,
    Submission,
    SubmissionStatus,
)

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


@retry_on_lock()
async def transition_stage(job_id: str, new_stage: JobStage, *, reason: str = "") -> JobWorkflow:
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            raise ValueError(f"No JobWorkflow for job_id={job_id}")

        now = datetime.utcnow()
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


@retry_on_lock()
async def snooze_job(job_id: str, days: int = 3) -> JobWorkflow:
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            raise ValueError(f"No JobWorkflow for job_id={job_id}")
        now = datetime.utcnow()
        wf.snoozed_until = now + timedelta(days=days)
        wf.last_snoozed_at = now
        log = EventLog(action=f"snooze:{days}d", job_id=job_id, approved_by_user=True)
        session.add(log)
        return wf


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
        now = datetime.utcnow()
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


@retry_on_lock()
async def create_pending_action(action_type: ActionType, payload: dict) -> PendingAction:
    async with get_session() as session:
        action = PendingAction(
            action_type=action_type,
            payload=payload,
            expires_at=datetime.utcnow() + timedelta(hours=PENDING_ACTION_TTL_HOURS),
        )
        session.add(action)
        await session.flush()
        return action


@retry_on_lock()
async def resolve_pending_action(action_id: str, outcome: str) -> PendingAction | None:
    async with get_session() as session:
        action = await session.scalar(select(PendingAction).where(PendingAction.id == action_id))
        if action is None:
            return None
        if action.expires_at < datetime.utcnow():
            return None  # expired
        if action.resolved_at is not None:
            return None
        action.resolved_at = datetime.utcnow()
        action.outcome = outcome
        return action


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

        now = datetime.utcnow()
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
