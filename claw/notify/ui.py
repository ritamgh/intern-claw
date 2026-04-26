import sys
from datetime import datetime
from urllib.parse import urlparse

from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from claw.db import get_session as _get_session
from claw.models import (
    FOLLOWUP_PENDING_STATUSES,
    ActionType,
    Job,
    JobStage,
    JobWorkflow,
    Score,
    Submission,
    SubmissionStatus,
)
from claw.notify.formatting import _escape, job_card, materials_ready_card, submission_card
from claw.schemas import parse_generated_pack
from claw.time_utils import ensure_utc, utc_now
from claw.tracker.service import create_pending_action as _create_pending_action

_LIST_FILTER_LABELS = {
    JobStage.discovered.value: "Discovered",
    JobStage.shortlisted.value: "Shortlisted",
    JobStage.materials_ready.value: "Ready",
    JobStage.skipped.value: "Skipped",
    JobStage.not_scored.value: "Not Scored",
    JobStage.archived.value: "Archived",
    SubmissionStatus.submitted.value: "Submitted",
    SubmissionStatus.waiting_reply.value: "Waiting",
    SubmissionStatus.followup_1_sent.value: "F1 Sent",
    SubmissionStatus.followup_2_sent.value: "F2 Sent",
    SubmissionStatus.interviewing.value: "Interview",
    SubmissionStatus.offer.value: "Offer",
    SubmissionStatus.rejected.value: "Rejected",
    SubmissionStatus.accepted.value: "Accepted",
    SubmissionStatus.declined.value: "Declined",
}
_LIST_FILTER_ORDER = [
    JobStage.discovered.value,
    JobStage.shortlisted.value,
    JobStage.materials_ready.value,
    JobStage.skipped.value,
    JobStage.archived.value,
    SubmissionStatus.submitted.value,
    SubmissionStatus.waiting_reply.value,
    SubmissionStatus.followup_1_sent.value,
    SubmissionStatus.followup_2_sent.value,
    SubmissionStatus.interviewing.value,
    SubmissionStatus.offer.value,
    SubmissionStatus.rejected.value,
    SubmissionStatus.accepted.value,
    SubmissionStatus.declined.value,
]


def _compat_attr(name: str, default):
    handlers = sys.modules.get("claw.notify.handlers")
    return getattr(handlers, name, default) if handlers is not None else default


def _session_factory():
    return _compat_attr("get_session", _get_session)


def _pending_action_factory():
    return _compat_attr("create_pending_action", _create_pending_action)


def _stage_value(stage: JobStage | str | None) -> str:
    if stage is None:
        return ""
    return stage.value if hasattr(stage, "value") else str(stage)


def _normalize_list_filter(filter_arg: str | None) -> str:
    if not filter_arg:
        return JobStage.discovered.value
    filter_arg = filter_arg.lower()
    valid = {s.value for s in SubmissionStatus} | {s.value for s in JobStage}
    return filter_arg if filter_arg in valid else JobStage.discovered.value


def _status_value(status: SubmissionStatus | str | None) -> str:
    if status is None:
        return ""
    return status.value if hasattr(status, "value") else str(status)


def _is_snoozed(workflow: JobWorkflow | None) -> bool:
    if workflow is None or workflow.snoozed_until is None:
        return False
    snoozed_until = ensure_utc(workflow.snoozed_until)
    return snoozed_until is not None and snoozed_until > utc_now()


def _list_filter_keyboard(selected_filter: str | None = None) -> InlineKeyboardMarkup:
    selected = _normalize_list_filter(selected_filter) if selected_filter else None
    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []

    for filter_value in _LIST_FILTER_ORDER:
        label = _LIST_FILTER_LABELS[filter_value]
        if filter_value == selected:
            label = f"• {label}"
        current_row.append(InlineKeyboardButton(label, callback_data=f"list_filter:{filter_value}"))
        if len(current_row) == 3:
            rows.append(current_row)
            current_row = []

    if current_row:
        rows.append(current_row)

    return InlineKeyboardMarkup(rows) if rows else None


async def _pending_button(
    text: str,
    action_type: ActionType,
    payload: dict,
) -> InlineKeyboardButton:
    action = await _pending_action_factory()(action_type, payload)
    return InlineKeyboardButton(text, callback_data=action.id)


async def _archive_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "📦 Archive",
        ActionType.archive_job,
        {"job_id": job_id, "callback_action": "archive"},
    )


async def _shortlist_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "✓ Shortlist",
        ActionType.shortlist_job,
        {"job_id": job_id, "callback_action": "shortlist"},
    )


async def _skip_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "✗ Skip",
        ActionType.skip_job,
        {"job_id": job_id, "callback_action": "skip"},
    )


async def _restore_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "↩ Restore",
        ActionType.restore_job,
        {"job_id": job_id, "callback_action": "restore"},
    )


async def _pack_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "✉ Draft Pack",
        ActionType.generate_pack,
        {"job_id": job_id, "callback_action": "pack"},
    )


async def _apply_prompt_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "📝 Mark Applied",
        ActionType.mark_applied,
        {"job_id": job_id, "callback_action": "apply_prompt"},
    )


async def _outreach_button(job_id: str, kind: str) -> InlineKeyboardButton:
    label = "✉ Draft Follow-up" if kind == "followup" else "🙏 Draft Thank-you"
    return await _pending_button(
        label,
        ActionType.send_outreach,
        {"job_id": job_id, "kind": kind, "callback_action": "draft_outreach"},
    )


async def _unsnooze_button(job_id: str) -> InlineKeyboardButton:
    return await _pending_button(
        "🔔 Unsnooze",
        ActionType.unsnooze_job,
        {"job_id": job_id, "callback_action": "unsnooze"},
    )


async def _snooze_button(job_id: str, days: int = 3) -> InlineKeyboardButton:
    return await _pending_button(
        f"⏰ Snooze {days}d",
        ActionType.snooze_job,
        {"job_id": job_id, "days": days, "callback_action": "snooze"},
    )


async def _send_job_surface(reply_text, job, score, workflow, submission) -> None:
    if submission is not None:
        status = _status_value(submission.status)
        keyboard = await _submission_keyboard(job.id, status, is_snoozed=_is_snoozed(workflow))
        await reply_text(
            submission_card(job, submission),
            parse_mode="MarkdownV2",
            reply_markup=keyboard,
        )
        return

    keyboard = await _job_keyboard(job.id, stage=workflow.stage if workflow else None, is_snoozed=_is_snoozed(workflow))
    if _stage_value(workflow.stage if workflow else None) == JobStage.materials_ready.value:
        saved_pack = parse_generated_pack(workflow.notes if workflow else None)
        if saved_pack is not None:
            await reply_text(
                materials_ready_card(job, score, workflow, saved_pack),
                parse_mode="MarkdownV2",
                reply_markup=keyboard,
            )
            return

    await reply_text(job_card(job, score, workflow), parse_mode="MarkdownV2", reply_markup=keyboard)


def _match_status_label(workflow: JobWorkflow | None, submission: Submission | None) -> str:
    if submission is not None:
        return _status_value(submission.status)
    return _stage_value(workflow.stage if workflow else None) or "unknown"


def _lookup_list_card(query: str, rows: list[tuple[Job, Score | None, JobWorkflow | None, Submission | None]], *, include_scores: bool) -> str:
    header = f"*Matches for:* {_escape(query)}"
    lines = [header]

    for row in rows[:5]:
        fuzzy_score = None
        if include_scores:
            job, score, workflow, submission, fuzzy_score = row  # type: ignore[misc]
        else:
            job, score, workflow, submission = row

        status = _match_status_label(workflow, submission)
        suffix = f"  ·  score {_escape(f'{int(round(fuzzy_score))}')}" if fuzzy_score is not None else ""
        lines.append(
            f"• *{_escape(job.company)}* — {_escape(job.title)}\n"
            f"  {_escape(status)}  ·  `{job.id}`{suffix}"
        )

    return "\n".join(lines)


def _parse_bool_arg(raw_value: str) -> bool:
    lowered = raw_value.lower()
    if lowered in {"true", "yes", "1"}:
        return True
    if lowered in {"false", "no", "0"}:
        return False
    raise ValueError("internship_flag must be true/false/yes/no/1/0")


def _parse_iso_datetime(raw_value: str) -> datetime:
    normalized = raw_value[:-1] + "+00:00" if raw_value.endswith("Z") else raw_value
    try:
        return datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("posted_date must be ISO date/datetime") from exc


def _parse_edit_value(field: str, raw_value: str):
    if field == "internship_flag":
        return _parse_bool_arg(raw_value)
    if field == "posted_date":
        return _parse_iso_datetime(raw_value)
    if field == "link":
        parsed = urlparse(raw_value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("link must be a valid http(s) URL")
        return raw_value
    return raw_value


def _empty_list_message(label: str) -> str:
    return _escape(f'No jobs at stage "{label}".')


async def _send_list_results(reply_text, filter_arg: str) -> None:
    normalized_filter = _normalize_list_filter(filter_arg)
    post_submit_filters = {s.value for s in SubmissionStatus}
    pre_submit_stages = {s.value for s in JobStage}
    label = normalized_filter.replace("_", " ").title()

    if normalized_filter in post_submit_filters:
        async with _session_factory()() as session:
            rows = (
                await session.execute(
                    select(Job, Submission, JobWorkflow)
                    .join(Submission, Submission.job_id == Job.id)
                    .outerjoin(JobWorkflow, JobWorkflow.job_id == Job.id)
                    .where(Submission.status == normalized_filter)
                    .order_by(Submission.applied_at.desc())
                    .limit(10)
                )
            ).all()
        if not rows:
            await reply_text(
                _empty_list_message(label),
                parse_mode="MarkdownV2",
            )
            return
        for job, sub, wf in rows:
            await _send_job_surface(reply_text, job, None, wf, sub)
        return

    stage = (
        normalized_filter
        if normalized_filter in pre_submit_stages
        else JobStage.discovered.value
    )
    async with _session_factory()() as session:
        rows = (
            await session.execute(
                select(Job, Score, JobWorkflow)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Score, Score.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(JobWorkflow.stage == stage, Submission.id.is_(None))
                .order_by(Job.created_at.desc())
                .limit(10)
            )
        ).all()
    if not rows:
        await reply_text(_empty_list_message(label), parse_mode="MarkdownV2")
        return
    for job, score, wf in rows:
        await _send_job_surface(reply_text, job, score, wf, None)


async def _submission_keyboard(
    job_id: str,
    status: str,
    *,
    is_snoozed: bool = False,
) -> InlineKeyboardMarkup | None:
    """Return action buttons for a submission card based on current status."""
    rows: list[list[InlineKeyboardButton]] = []
    if status == "submitted":
        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        "⏳ Waiting", callback_data=f"sub_status:{job_id}:waiting_reply"
                    ),
                    InlineKeyboardButton(
                        "✉ Follow-up 1", callback_data=f"sub_status:{job_id}:followup_1_sent"
                    ),
                ],
                [
                    InlineKeyboardButton(
                        "✓ Interviewing", callback_data=f"sub_status:{job_id}:interviewing"
                    ),
                    InlineKeyboardButton(
                        "✗ Rejected", callback_data=f"sub_status:{job_id}:rejected"
                    ),
                ],
            ]
        )
    elif status == "waiting_reply":
        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        "✉ Follow-up 1", callback_data=f"sub_status:{job_id}:followup_1_sent"
                    ),
                    InlineKeyboardButton(
                        "✓ Interviewing", callback_data=f"sub_status:{job_id}:interviewing"
                    ),
                ],
                [InlineKeyboardButton("✗ Rejected", callback_data=f"sub_status:{job_id}:rejected")],
            ]
        )
    elif status == "followup_1_sent":
        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        "✉ Follow-up 2", callback_data=f"sub_status:{job_id}:followup_2_sent"
                    ),
                    InlineKeyboardButton(
                        "✓ Interviewing", callback_data=f"sub_status:{job_id}:interviewing"
                    ),
                ],
                [InlineKeyboardButton("✗ Rejected", callback_data=f"sub_status:{job_id}:rejected")],
            ]
        )
    elif status == "followup_2_sent":
        rows.append(
            [
                InlineKeyboardButton("✓ Interviewing", callback_data=f"sub_status:{job_id}:interviewing"),
                InlineKeyboardButton("✗ Rejected", callback_data=f"sub_status:{job_id}:rejected"),
            ]
        )
    elif status == "interviewing":
        rows.append(
            [
                InlineKeyboardButton("🎉 Offer!", callback_data=f"sub_status:{job_id}:offer"),
                InlineKeyboardButton("✗ Rejected", callback_data=f"sub_status:{job_id}:rejected"),
            ]
        )
    elif status == "offer":
        rows.append(
            [
                InlineKeyboardButton("✓ Accept", callback_data=f"sub_status:{job_id}:accepted"),
                InlineKeyboardButton("✗ Decline", callback_data=f"sub_status:{job_id}:declined"),
            ]
        )

    if status in {value.value for value in FOLLOWUP_PENDING_STATUSES}:
        rows.append([await _outreach_button(job_id, "followup")])
    elif status in {SubmissionStatus.interviewing.value, SubmissionStatus.offer.value}:
        rows.append([await _outreach_button(job_id, "thankyou")])

    if is_snoozed:
        rows.append([await _unsnooze_button(job_id)])

    return InlineKeyboardMarkup(rows) if rows else None


async def _job_keyboard(
    job_id: str,
    *,
    stage: JobStage | str | None,
    is_snoozed: bool = False,
) -> InlineKeyboardMarkup:
    stage_value = _stage_value(stage)
    rows: list[list[InlineKeyboardButton]] = []

    if stage_value == JobStage.skipped.value:
        rows.append([await _restore_button(job_id)])
    elif stage_value == JobStage.discovered.value:
        rows.extend(
            [
                [
                    await _shortlist_button(job_id),
                    await _skip_button(job_id),
                ],
                [await _archive_button(job_id)],
            ]
        )
    elif stage_value == JobStage.shortlisted.value:
        rows.extend(
            [
                [
                    await _pack_button(job_id),
                    await _apply_prompt_button(job_id),
                ],
                [
                    await _skip_button(job_id),
                    await _archive_button(job_id),
                ],
            ]
        )
    elif stage_value == JobStage.materials_ready.value:
        rows.extend(
            [
                [
                    await _pack_button(job_id),
                    await _apply_prompt_button(job_id),
                ],
                [await _archive_button(job_id)],
            ]
        )

    if stage_value in {
        JobStage.discovered.value,
        JobStage.shortlisted.value,
        JobStage.materials_ready.value,
    }:
        if is_snoozed:
            rows.append([await _unsnooze_button(job_id)])
        else:
            rows.append([await _snooze_button(job_id)])
    elif stage_value == JobStage.skipped.value and is_snoozed:
        rows.append([await _unsnooze_button(job_id)])

    return InlineKeyboardMarkup(rows)
