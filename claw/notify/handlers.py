import logging
from datetime import datetime
from urllib.parse import urlparse

import yaml
from rapidfuzz import fuzz
from sqlalchemy import func, or_, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from claw.config import MASTER_RESUME_PATH, settings
from claw.db import get_session
from claw.ingest.url import ingest_url
from claw.models import (
    FOLLOWUP_PENDING_STATUSES,
    ActionType,
    Job,
    JobStage,
    JobWorkflow,
    Score,
    Submission,
    SubmissionStatus,
    UserProfile,
)
from claw.notify.formatting import (
    HELP_TEXT,
    _escape,
    digest_card,
    followup_reminder_card,
    job_card,
    materials_ready_card,
    profile_card,
    submission_card,
)
from claw.schemas import ProfileData, parse_generated_pack
from claw.scoring.rules import score_job
from claw.time_utils import ensure_utc, utc_now
from claw.tracker.service import (
    append_submission_note,
    create_pending_action,
    log_event,
    transition_stage,
    unsnooze_job,
    update_job_field,
    update_scraper_config,
    update_submission_status,
)

logger = logging.getLogger(__name__)

_LIST_FILTER_LABELS = {
    JobStage.discovered.value: "Discovered",
    JobStage.shortlisted.value: "Shortlisted",
    JobStage.materials_ready.value: "Ready",
    JobStage.skipped.value: "Skipped",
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
_FUZZY_LOOKUP_THRESHOLD = 70


def _auth(update: Update) -> bool:
    user = update.effective_user
    return user is not None and user.id == settings.telegram_allowed_user_id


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
    selected = _normalize_list_filter(selected_filter)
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

    return InlineKeyboardMarkup(rows)


async def _pending_button(
    text: str,
    action_type: ActionType,
    payload: dict,
) -> InlineKeyboardButton:
    action = await create_pending_action(action_type, payload)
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


async def _send_list_results(reply_text, filter_arg: str) -> None:
    normalized_filter = _normalize_list_filter(filter_arg)
    post_submit_filters = {s.value for s in SubmissionStatus}
    pre_submit_stages = {s.value for s in JobStage}

    async with get_session() as session:
        if normalized_filter in post_submit_filters:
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
                await reply_text(f"No jobs with status '{normalized_filter}'.")
                return
            for job, sub, wf in rows:
                await _send_job_surface(reply_text, job, None, wf, sub)
            return

        stage = (
            normalized_filter
            if normalized_filter in pre_submit_stages
            else JobStage.discovered.value
        )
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
            await reply_text(f"No jobs at stage '{stage}'.")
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
                    await _skip_button(job_id),
                ],
                [await _archive_button(job_id)],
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


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        # Seed from YAML
        try:
            with MASTER_RESUME_PATH.open() as f:
                data = yaml.safe_load(f)
            p = ProfileData(**data)
            from claw.ingest.scrapers.base import ScraperConfig

            async with get_session() as session:
                new_profile = UserProfile(**p.model_dump())
                new_profile.scraper_config = ScraperConfig.from_profile(new_profile).to_dict()
                session.add(new_profile)
            await update.message.reply_text("Profile seeded from master_resume.yaml ✅")
        except FileNotFoundError:
            await update.message.reply_text(
                f"No {MASTER_RESUME_PATH} found. Create it first, then run /start again."
            )
        except Exception as exc:
            await update.message.reply_text(f"Error seeding profile: {exc}")
    else:
        await update.message.reply_text(
            f"Welcome back, {profile.name}! Use /help for commands.",
            parse_mode=None,
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    await update.message.reply_text(HELP_TEXT, parse_mode="MarkdownV2")


async def ingest_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /ingest <url>")
        return

    url = context.args[0]
    msg = await update.message.reply_text("⏳ Fetching and scoring…")

    try:
        job, is_new = await ingest_url(url)
    except Exception as exc:
        await msg.edit_text(f"❌ Failed to ingest: {exc}")
        return

    if not is_new:
        from claw.notify.formatting import _escape

        await msg.edit_text(
            f"Already tracked: {_escape(job.company)} — {_escape(job.title)}\nJob ID: `{job.id}`",
            parse_mode="MarkdownV2",
        )
        return

    # Score the job
    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await msg.edit_text("No profile found. Run /start first.")
        return

    breakdown = await score_job(job, profile)

    async with get_session() as session:
        score_row = Score(
            job_id=job.id,
            skill_match=breakdown.skill_match,
            preference=breakdown.preference,
            internship_suitability=breakdown.internship_suitability,
            ease_of_application=breakdown.ease_of_application,
            freshness=breakdown.freshness,
            referral_potential=breakdown.referral_potential,
            total=breakdown.total,
            reasoning=breakdown.reasoning,
        )
        session.add(score_row)

    async with get_session() as session:
        job_full = await session.get(Job, job.id)
        score_full = await session.scalar(select(Score).where(Score.job_id == job.id))
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job.id))

    card = job_card(job_full, score_full, wf)
    keyboard = await _job_keyboard(job.id, stage=wf.stage if wf else None)
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=keyboard)
    await log_event("ingest", job_id=job.id, details={"url": url, "total": breakdown.total})


async def top_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if context.args:
        try:
            n = int(context.args[0])
        except ValueError:
            await update.message.reply_text("Usage: /top [n] where n is an integer.")
            return
        if n <= 0:
            await update.message.reply_text("Usage: /top [n] where n is a positive integer.")
            return
    else:
        n = 5
    now = utc_now()

    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Score, JobWorkflow)
                .join(Score, Score.job_id == Job.id)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(
                    JobWorkflow.stage == JobStage.shortlisted,
                    Submission.id.is_(None),
                    (JobWorkflow.snoozed_until.is_(None)) | (JobWorkflow.snoozed_until <= now),
                )
                .order_by(Score.total.desc())
                .limit(n)
            )
        ).all()

    if not rows:
        await update.message.reply_text("No shortlisted jobs yet. Use /ingest to add one.")
        return

    for job, score, wf in rows:
        card = job_card(job, score, wf)
        keyboard = await _job_keyboard(job.id, stage=wf.stage if wf else None)
        await update.message.reply_text(card, parse_mode="MarkdownV2", reply_markup=keyboard)


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    filter_arg = _normalize_list_filter(context.args[0] if context.args else None)
    await update.message.reply_text(
        f"Choose a list filter. Current: {_LIST_FILTER_LABELS[filter_arg]}",
        reply_markup=_list_filter_keyboard(filter_arg),
    )
    await _send_list_results(update.message.reply_text, filter_arg)


async def _load_job_bundle(job_id: str):
    async with get_session() as session:
        return (
            await session.execute(
                select(Job, Score, JobWorkflow, Submission)
                .outerjoin(Score, Score.job_id == Job.id)
                .outerjoin(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(Job.id == job_id)
            )
        ).first()


async def job_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    query = " ".join(context.args or []).strip()
    if not query:
        await update.message.reply_text("Usage: /job <job_id|company|title>")
        return

    exact_row = await _load_job_bundle(query)
    if exact_row is not None:
        job, score, workflow, submission = exact_row
        await _send_job_surface(update.message.reply_text, job, score, workflow, submission)
        return

    async with get_session() as session:
        substring_rows = (
            await session.execute(
                select(Job, Score, JobWorkflow, Submission)
                .outerjoin(Score, Score.job_id == Job.id)
                .outerjoin(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(
                    or_(
                        Job.company.ilike(f"%{query}%"),
                        Job.title.ilike(f"%{query}%"),
                    )
                )
                .order_by(Job.updated_at.desc())
                .limit(5)
            )
        ).all()

        if len(substring_rows) == 1:
            job, score, workflow, submission = substring_rows[0]
            await _send_job_surface(update.message.reply_text, job, score, workflow, submission)
            return

        if substring_rows:
            await update.message.reply_text(
                _lookup_list_card(query, substring_rows, include_scores=False),
                parse_mode="MarkdownV2",
            )
            return

        all_rows = (
            await session.execute(
                select(Job, Score, JobWorkflow, Submission)
                .outerjoin(Score, Score.job_id == Job.id)
                .outerjoin(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .order_by(Job.updated_at.desc())
            )
        ).all()

    fuzzy_matches = sorted(
        [
            (
                job,
                score,
                workflow,
                submission,
                fuzz.WRatio(query.lower(), f"{job.company} {job.title}".lower()),
            )
            for job, score, workflow, submission in all_rows
        ],
        key=lambda item: item[4],
        reverse=True,
    )

    strong_matches = [row for row in fuzzy_matches if row[4] >= _FUZZY_LOOKUP_THRESHOLD][:5]
    if not strong_matches:
        await update.message.reply_text(f"No jobs found for '{query}'.")
        return

    await update.message.reply_text(
        _lookup_list_card(query, strong_matches, include_scores=True),
        parse_mode="MarkdownV2",
    )


async def snoozed_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    now = utc_now()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Score, JobWorkflow, Submission)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Score, Score.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(
                    JobWorkflow.snoozed_until.is_not(None),
                    JobWorkflow.snoozed_until > now,
                    JobWorkflow.stage != JobStage.archived,
                )
                .order_by(JobWorkflow.snoozed_until.asc(), Job.updated_at.desc())
                .limit(10)
            )
        ).all()

    if not rows:
        await update.message.reply_text("No snoozed jobs right now.")
        return

    for job, score, workflow, submission in rows:
        await _send_job_surface(update.message.reply_text, job, score, workflow, submission)


async def unsnooze_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /unsnooze <job_id>")
        return

    job_id = context.args[0]
    try:
        await unsnooze_job(job_id)
        await update.message.reply_text(f"🔔 Unsnoozed {job_id[:8]}…")
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}")


async def edit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if len(context.args or []) < 2:
        await update.message.reply_text("Usage: /edit <job_id> field=value")
        return

    job_id = context.args[0]
    edit_arg = " ".join(context.args[1:]).strip()
    field, sep, raw_value = edit_arg.partition("=")
    field = field.strip()
    raw_value = raw_value.strip()
    if not sep or not field or not raw_value:
        await update.message.reply_text("Usage: /edit <job_id> field=value")
        return

    try:
        parsed_value = _parse_edit_value(field, raw_value)
        await update_job_field(job_id, field, parsed_value)
        await update.message.reply_text(f"✅ Updated {field} for {job_id[:8]}…")
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}")


async def note_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if len(context.args or []) < 2:
        await update.message.reply_text("Usage: /note <job_id> <text>")
        return

    job_id = context.args[0]
    note_text = " ".join(context.args[1:]).strip()
    if not note_text:
        await update.message.reply_text("Usage: /note <job_id> <text>")
        return

    try:
        await append_submission_note(job_id, note_text)
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}")
        return

    bundle = await _load_job_bundle(job_id)
    if bundle is None:
        await update.message.reply_text("✅ Note added.")
        return

    job, score, workflow, submission = bundle
    await update.message.reply_text("✅ Note added.")
    await _send_job_surface(update.message.reply_text, job, score, workflow, submission)


async def restore_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /restore <job_id>")
        return
    job_id = context.args[0]
    try:
        await transition_stage(job_id, JobStage.discovered)
        await update.message.reply_text(f"↩ Job {job_id[:8]}… moved back to discovered.")
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}")


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if len(context.args or []) < 2:
        await update.message.reply_text(
            "Usage: /status <job_id> <new_status>\n"
            "Valid statuses: waiting_reply · followup_1_sent · followup_2_sent · "
            "interviewing · offer · rejected · accepted · declined"
        )
        return
    job_id, new_status_str = context.args[0], context.args[1]
    try:
        new_status = SubmissionStatus(new_status_str)
    except ValueError:
        await update.message.reply_text(f"Unknown status: {new_status_str}")
        return
    try:
        await update_submission_status(job_id, new_status)
        await update.message.reply_text(f"✅ Status updated to {new_status_str}")
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}")


async def ingest_html_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    # Accept HTML/text from: (a) replied-to message, (b) text after command
    content = ""
    if update.message.reply_to_message:
        content = update.message.reply_to_message.text or ""
    if not content and context.args:
        content = " ".join(context.args)

    if len(content) < 50:
        await update.message.reply_text(
            "Paste a job description or reply to one with /ingest_html\n"
            "Usage: /ingest_html <job description text>"
        )
        return

    msg = await update.message.reply_text("⏳ Extracting from pasted content…")

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
    if profile is None:
        await msg.edit_text("No profile. Run /start first.")
        return

    from claw.ingest.url import ingest_html
    from claw.notify.formatting import _escape

    try:
        job, is_new = await ingest_html(content)
    except Exception as exc:
        await msg.edit_text(f"❌ Extraction failed: {exc}")
        return

    if not is_new:
        await msg.edit_text(
            f"Already tracked: {_escape(job.company)} — {_escape(job.title)}\nJob ID: `{job.id}`",
            parse_mode="MarkdownV2",
        )
        return

    breakdown = await score_job(job, profile)

    async with get_session() as session:
        score_row = Score(
            job_id=job.id,
            skill_match=breakdown.skill_match,
            preference=breakdown.preference,
            internship_suitability=breakdown.internship_suitability,
            ease_of_application=breakdown.ease_of_application,
            freshness=breakdown.freshness,
            referral_potential=breakdown.referral_potential,
            total=breakdown.total,
            reasoning=breakdown.reasoning,
        )
        session.add(score_row)

    async with get_session() as session:
        job_full = await session.get(Job, job.id)
        score_full = await session.scalar(select(Score).where(Score.job_id == job.id))
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job.id))

    card = job_card(job_full, score_full, wf)
    keyboard = await _job_keyboard(job.id, stage=wf.stage if wf else None)
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=keyboard)
    await log_event("ingest_html", job_id=job.id)


async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    if context.args and context.args[0] == "set":
        # /profile set key=value
        if len(context.args) < 2 or "=" not in context.args[1]:
            await update.message.reply_text("Usage: /profile set key=value")
            return
        key, _, value = context.args[1].partition("=")
        async with get_session() as session:
            profile = await session.scalar(select(UserProfile).limit(1))
            if profile is None:
                await update.message.reply_text("No profile. Run /start first.")
                return
            if not hasattr(profile, key):
                await update.message.reply_text(f"Unknown field: {key}")
                return
            current = getattr(profile, key)
            if isinstance(current, list):
                setattr(profile, key, [v.strip() for v in value.split(",")])
            else:
                setattr(profile, key, value)
        await update.message.reply_text(f"Updated {key} ✅")
        return

    if context.args and context.args[0] == "reseed":
        action = await create_pending_action(
            ActionType.reseed_profile,
            {"initiated_by": "user", "callback_action": "reseed_confirm"},
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✓ Confirm reseed", callback_data=action.id),
                    InlineKeyboardButton("✗ Cancel", callback_data=f"cancel:{action.id}"),
                ]
            ]
        )
        await update.message.reply_text(
            "⚠️ This will overwrite your DB profile from master_resume.yaml. Confirm?",
            reply_markup=keyboard,
        )
        return

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await update.message.reply_text("No profile found. Run /start first.")
        return

    await update.message.reply_text(profile_card(profile), parse_mode="MarkdownV2")


async def pack_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /pack <job_id>")
        return

    job_id = context.args[0]
    msg = await update.message.reply_text("⏳ Generating pack…")

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        job = await session.get(Job, job_id)
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))

    if profile is None:
        await msg.edit_text("No profile found. Run /start first.")
        return
    if job is None:
        await msg.edit_text(f"Job {job_id[:8]}… not found.")
        return
    if wf is None:
        await msg.edit_text(f"❌ No workflow found for job {job_id[:8]}…")
        return

    stage_value = _stage_value(wf.stage)
    if stage_value not in {JobStage.shortlisted.value, JobStage.materials_ready.value}:
        await msg.edit_text(
            "⚠️ Shortlist this job before generating a pack.\n"
            "Valid stages for /pack: shortlisted or materials_ready."
        )
        return

    try:
        import asyncio

        from claw.generation.outreach import generate_outreach
        from claw.generation.resume import generate_bullets, load_resume
        from claw.generation.summary import generate_summary
        from claw.notify.formatting import pack_card
        from claw.schemas import GeneratedPack

        resume = load_resume(profile.resume_path)
        summary_text, bullets, outreach_text = await asyncio.gather(
            generate_summary(job, profile),
            generate_bullets(job, resume),
            generate_outreach("cold", job, resume),
        )
    except Exception as exc:
        logger.exception("Pack generation failed for job_id=%s", job_id)
        await msg.edit_text(f"❌ Pack generation failed: {exc}")
        return

    pack = GeneratedPack(summary=summary_text, bullets=bullets, outreach=outreach_text)

    try:
        if stage_value == JobStage.shortlisted.value:
            await transition_stage(job_id, JobStage.materials_ready)
    except ValueError as exc:
        await msg.edit_text(
            f"❌ Cannot mark pack ready: {exc}\n\nShortlist the job first with ✓ Shortlist."
        )
        return

    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf:
            if wf.materials_ready_at is None:
                wf.materials_ready_at = utc_now()
            wf.notes = pack.model_dump_json()

    apply_keyboard = await _job_keyboard(job_id, stage=JobStage.materials_ready)
    card = pack_card(job, pack)
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=apply_keyboard)
    await log_event("pack_generated", job_id=job_id)


async def apply_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /apply <job_id>")
        return

    job_id = context.args[0]
    async with get_session() as session:
        job = await session.get(Job, job_id)
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        existing_submission = await session.scalar(
            select(Submission).where(Submission.job_id == job_id)
        )

    if job is None:
        await update.message.reply_text(f"Job {job_id[:8]}… not found.")
        return

    if existing_submission is not None:
        await update.message.reply_text("This job is already marked as applied.")
        return

    stage_val = _stage_value(wf.stage if wf else None)
    if stage_val != JobStage.materials_ready.value:
        await update.message.reply_text(
            f"⚠️ Can only apply to jobs at stage 'materials_ready' (current: {stage_val}).\n"
            "Run /pack first to generate materials."
        )
        return

    action = await create_pending_action(
        ActionType.mark_applied,
        {"job_id": job_id, "callback_action": "apply_confirm"},
    )
    from claw.notify.formatting import _escape

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✓ Confirm apply", callback_data=action.id),
                InlineKeyboardButton("✗ Cancel", callback_data=f"cancel:{action.id}"),
            ]
        ]
    )
    await update.message.reply_text(
        f"📝 Mark *{_escape(job.company)} — {_escape(job.title)}* as applied?",
        parse_mode="MarkdownV2",
        reply_markup=keyboard,
    )


async def followups_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    now = utc_now()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Submission, JobWorkflow)
                .join(Submission, Submission.job_id == Job.id)
                .outerjoin(JobWorkflow, JobWorkflow.job_id == Job.id)
                .where(
                    Submission.follow_up_due.is_not(None),
                    Submission.follow_up_due <= now,
                    Submission.status.in_(FOLLOWUP_PENDING_STATUSES),
                    or_(
                        JobWorkflow.job_id.is_(None),
                        JobWorkflow.snoozed_until.is_(None),
                        JobWorkflow.snoozed_until <= now,
                    ),
                )
                .order_by(Submission.follow_up_due.asc())
                .limit(10)
            )
        ).all()

    if not rows:
        await update.message.reply_text("No follow-ups due. You're all caught up ✅")
        return

    for job, sub, wf in rows:
        status_val = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
        keyboard = await _submission_keyboard(job.id, status_val, is_snoozed=_is_snoozed(wf))
        await update.message.reply_text(
            followup_reminder_card(job, sub),
            parse_mode="MarkdownV2",
            reply_markup=keyboard,
        )


async def digest_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    now = utc_now()

    async with get_session() as session:
        shortlisted_rows = (
            await session.execute(
                select(Job, Score, JobWorkflow)
                .join(Score, Score.job_id == Job.id)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(
                    JobWorkflow.stage == JobStage.shortlisted,
                    Submission.id.is_(None),
                    (JobWorkflow.snoozed_until.is_(None)) | (JobWorkflow.snoozed_until <= now),
                )
                .order_by(Score.total.desc())
                .limit(3)
            )
        ).all()

        followup_count = (
            await session.scalar(
                select(func.count(Submission.id))
                .outerjoin(JobWorkflow, JobWorkflow.job_id == Submission.job_id)
                .where(
                    Submission.follow_up_due.is_not(None),
                    Submission.follow_up_due <= now,
                    Submission.status.in_(FOLLOWUP_PENDING_STATUSES),
                    or_(
                        JobWorkflow.job_id.is_(None),
                        JobWorkflow.snoozed_until.is_(None),
                        JobWorkflow.snoozed_until <= now,
                    ),
                )
            )
            or 0
        )

    class _JobWithScore:
        def __init__(self, job, score, wf):
            self.id = job.id
            self.company = job.company
            self.title = job.title
            self.location = job.location
            self.link = job.link
            self.score = score

    jobs_with_scores = [_JobWithScore(j, s, w) for j, s, w in shortlisted_rows]
    card = digest_card(jobs_with_scores, followup_count=followup_count)
    await update.message.reply_text(card, parse_mode="MarkdownV2")


async def scrapers_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import claw.config as _cfg_mod

    user = update.effective_user
    if user is None or user.id != _cfg_mod.settings.telegram_allowed_user_id:
        return

    args = context.args or []

    # /scrapers run — trigger a manual scrape immediately
    if args and args[0] == "run":
        from claw.scheduler.jobs import _platform_ingest_job

        msg = await update.message.reply_text("⏳ Running platform scrape…")
        try:
            result = await _platform_ingest_job(context.application)
            if result.status == "skipped":
                reason = (
                    "platform ingest is disabled"
                    if result.reason == "disabled"
                    else "no profile exists; run /start first"
                )
                await msg.edit_text(f"⚠️ Platform scrape skipped: {reason}.")
                return
            await msg.edit_text(
                "✅ Platform scrape complete: "
                f"{result.total_new} new jobs, {result.total_scanned} scanned. "
                "Use /top to see results."
            )
        except Exception as exc:
            await msg.edit_text(f"❌ Scrape failed: {exc}")
        return

    # /scrapers set key=value
    if args and args[0] == "set":
        from claw.ingest.scrapers.base import ScraperConfig

        rest = " ".join(args[1:])
        if "=" not in rest:
            await update.message.reply_text("Usage: /scrapers set key=value")
            return
        key, _, value = rest.partition("=")
        key = key.strip()
        value = value.strip()

        bool_keys = {name for name in ScraperConfig.__dataclass_fields__ if name.endswith("_enabled")}

        coerced: object
        if key in bool_keys:
            if value.lower() not in ("true", "false", "1", "0"):
                await update.message.reply_text(f"❌ {key} must be true/false/1/0")
                return
            coerced = value.lower() in ("true", "1")
        elif key == "results_per_site":
            try:
                coerced = int(value)
            except ValueError:
                await update.message.reply_text("❌ results_per_site must be an integer")
                return
        elif key == "score_threshold":
            try:
                coerced = float(value)
            except ValueError:
                await update.message.reply_text("❌ score_threshold must be a number")
                return
        else:
            coerced = value

        try:
            await update_scraper_config({key: coerced})
            await update.message.reply_text(f"✅ Set {key} = {coerced!r}")
        except ValueError as exc:
            await update.message.reply_text(f"❌ {exc}")
        return

    # /scrapers — show current config
    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await update.message.reply_text("No profile found. Run /start first.")
        return

    from claw.ingest.scrapers.base import ScraperConfig

    cfg = ScraperConfig.merged_for_profile(profile).to_dict()

    bool_emoji = {True: "✅", False: "❌"}
    results_per_site = cfg.get("results_per_site", 20)
    score_threshold = cfg.get("score_threshold", 40)
    score_threshold_display = str(float(score_threshold))
    lines = [
        "*Scraper Config*",
        "",
        f"Query: {_escape(cfg.get('query', '') or '—')}",
        f"Location: {_escape(cfg.get('location', '') or '—')}",
        f"Results/site: {results_per_site}",
        f"Score threshold: {score_threshold_display}",
        "",
        f"LinkedIn:  {bool_emoji.get(cfg.get('linkedin_enabled', True), '?')}",
        f"Indeed:    {bool_emoji.get(cfg.get('indeed_enabled', True), '?')}",
        f"Glassdoor: {bool_emoji.get(cfg.get('glassdoor_enabled', True), '?')}",
        f"Naukri:    {bool_emoji.get(cfg.get('naukri_enabled', True), '?')}",
        "",
        _escape("/scrapers set key=value to change · /scrapers run to trigger now"),
    ]

    await update.message.reply_text("\n".join(lines), parse_mode="MarkdownV2")
