import asyncio
import logging

import yaml
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from claw.config import MASTER_RESUME_PATH, settings
from claw.db import get_session
from claw.generation.outreach import generate_outreach
from claw.generation.resume import generate_bullets, load_resume
from claw.generation.summary import generate_summary
from claw.models import (
    ActionType,
    Job,
    JobStage,
    JobWorkflow,
    Submission,
    SubmissionStatus,
    UserProfile,
)
from claw.notify.formatting import _escape, pack_card
from claw.notify.ui import (
    _job_keyboard,
    _list_filter_keyboard,
    _normalize_list_filter,
    _send_list_results,
    _stage_value,
)
from claw.schemas import GeneratedPack, ProfileData, extract_saved_bullets
from claw.time_utils import ensure_utc, utc_now
from claw.tracker.service import (
    create_pending_action,
    create_submission,
    log_event,
    resolve_pending_action,
    snooze_job,
    transition_stage,
    unsnooze_job,
    update_submission_status,
)

logger = logging.getLogger(__name__)


def _auth(update: Update) -> bool:
    user = update.effective_user
    return user is not None and user.id == settings.telegram_allowed_user_id


async def _apply_confirm_keyboard(job_id: str) -> InlineKeyboardMarkup:
    action = await create_pending_action(
        ActionType.mark_applied,
        {"job_id": job_id, "callback_action": "apply_confirm"},
    )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✓ Confirm apply", callback_data=action.id),
                InlineKeyboardButton("✗ Cancel", callback_data=f"cancel:{action.id}"),
            ]
        ]
    )


async def _show_apply_prompt(query, job_id: str) -> None:
    async with get_session() as session:
        job = await session.get(Job, job_id)
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        existing_submission = await session.scalar(
            select(Submission).where(Submission.job_id == job_id)
        )

    if job is None:
        await query.edit_message_text(f"Job not found: {job_id[:8]}…")
        return
    if existing_submission is not None:
        await query.edit_message_text("This job is already marked as applied.")
        return

    stage_value = _stage_value(wf.stage if wf else None)
    if stage_value == JobStage.shortlisted.value:
        await transition_stage(job_id, JobStage.materials_ready)
    elif stage_value != JobStage.materials_ready.value:
        await query.edit_message_text(
            f"⚠️ Can only apply to jobs at stage 'shortlisted' or 'materials_ready' (current: {stage_value}).\n"
            "Shortlist the job first."
        )
        return

    keyboard = await _apply_confirm_keyboard(job_id)
    await query.edit_message_text(
        f"📝 Mark *{_escape(job.company)} — {_escape(job.title)}* as applied?",
        parse_mode="MarkdownV2",
        reply_markup=keyboard,
    )


async def _confirm_reseed(query) -> None:
    try:
        with MASTER_RESUME_PATH.open() as f:
            data_yaml = yaml.safe_load(f)
        profile_data = ProfileData(**data_yaml)
        async with get_session() as session:
            profile = await session.scalar(select(UserProfile).limit(1))
            if profile is None:
                profile = UserProfile(**profile_data.model_dump())
                session.add(profile)
            else:
                for key, value in profile_data.model_dump().items():
                    setattr(profile, key, value)
        await query.edit_message_text("✅ Profile reseeded from master_resume.yaml.")
    except Exception as exc:
        await query.edit_message_text(f"❌ Reseed failed: {exc}")


async def _confirm_apply(query, pending_action) -> None:
    job_id = pending_action.payload.get("job_id", "")

    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        job = await session.get(Job, job_id)

    if job is None:
        await query.edit_message_text(f"Job not found: {job_id[:8]}…")
        return

    bullets_snapshot = extract_saved_bullets(wf.notes if wf else None)

    try:
        submission = await create_submission(job_id, follow_up_days=settings.follow_up_days)
    except ValueError as exc:
        await query.edit_message_text(f"⚠️ {exc}")
        return

    if bullets_snapshot:
        async with get_session() as session:
            sub_row = await session.scalar(select(Submission).where(Submission.id == submission.id))
            if sub_row:
                sub_row.tailored_bullets_snapshot = bullets_snapshot

    await query.edit_message_text(
        f"✅ Applied to *{_escape(job.company)}*\\! Follow\\-up in {settings.follow_up_days}d\\.",
        parse_mode="MarkdownV2",
    )


async def _handle_pack(query, job_id: str) -> None:
    await query.edit_message_text("⏳ Generating pack…")

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        job = await session.get(Job, job_id)
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))

    if profile is None:
        await query.edit_message_text("No profile. Run /start first.")
        return
    if job is None:
        await query.edit_message_text(f"Job not found: {job_id[:8]}…")
        return
    if wf is None:
        await query.edit_message_text(f"❌ No workflow found for job {job_id[:8]}…")
        return

    stage_value = _stage_value(wf.stage)
    if stage_value not in {JobStage.shortlisted.value, JobStage.materials_ready.value}:
        await query.edit_message_text(
            "⚠️ Shortlist this job before generating a pack.\n"
            "Valid stages for drafting: shortlisted or materials_ready."
        )
        return

    try:
        resume = load_resume(profile.resume_path)
        summary_text, bullets, outreach_text = await asyncio.gather(
            generate_summary(job, profile),
            generate_bullets(job, resume),
            generate_outreach("cold", job, resume),
        )
    except Exception as exc:
        await query.edit_message_text(f"❌ Pack generation failed: {exc}")
        return

    pack = GeneratedPack(summary=summary_text, bullets=bullets, outreach=outreach_text)

    try:
        if stage_value == JobStage.shortlisted.value:
            await transition_stage(job_id, JobStage.materials_ready)
    except ValueError as exc:
        await query.edit_message_text(
            f"❌ Cannot mark pack ready: {exc}\n\nShortlist the job first with ✓ Shortlist."
        )
        return

    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf:
            if wf.materials_ready_at is None:
                wf.materials_ready_at = utc_now()
            wf.notes = pack.model_dump_json()

    keyboard = await _job_keyboard(job_id, stage=JobStage.materials_ready)
    card = pack_card(job, pack)
    await query.edit_message_text(card, parse_mode="MarkdownV2", reply_markup=keyboard)
    await log_event("pack_generated", job_id=job_id)


async def _dispatch_outreach(query, pending_action) -> None:
    job_id = pending_action.payload.get("job_id", "")
    kind = pending_action.payload.get("kind", "")

    async with get_session() as session:
        job = await session.get(Job, job_id)
        submission = await session.scalar(select(Submission).where(Submission.job_id == job_id))
        profile = await session.scalar(select(UserProfile).limit(1))

    if job is None:
        await query.edit_message_text(f"Job not found: {job_id[:8]}…")
        return
    if submission is None:
        await query.edit_message_text("This job does not have a submission yet.")
        return
    if profile is None:
        await query.edit_message_text("No profile. Run /start first.")
        return
    if kind not in {"followup", "thankyou"}:
        await query.edit_message_text(f"Unknown outreach kind: {kind}")
        return

    resume = load_resume(profile.resume_path)
    if kind == "followup":
        applied_at = ensure_utc(submission.applied_at)
        days_since = 0 if applied_at is None else max(0, (utc_now() - applied_at).days)
        draft = await generate_outreach("followup", job, resume, days_since=days_since)
    else:
        draft = await generate_outreach("thankyou", job, resume)

    if kind == "followup":
        async with get_session() as session:
            sub_row = await session.scalar(select(Submission).where(Submission.job_id == job_id))
            if sub_row is not None:
                sub_row.outreach_sent = True

    await log_event("submission_outreach_drafted", job_id=job_id, details={"kind": kind})

    title = "Follow-up Draft" if kind == "followup" else "Thank-you Draft"
    body = f"*{_escape(title)}*\n\n{_escape(draft)}"
    if query.message is not None:
        await query.message.reply_text(body, parse_mode="MarkdownV2")
    else:
        await query.edit_message_text(body, parse_mode="MarkdownV2")


async def _dispatch_pending(query, pending_action) -> None:
    callback_action = pending_action.payload.get("callback_action", "")
    job_id = pending_action.payload.get("job_id", "")

    if callback_action == "restore":
        await transition_stage(job_id, JobStage.discovered)
        await query.edit_message_text(f"↩ Restored to discovered (job {job_id[:8]}…)")
        return

    if pending_action.action_type == ActionType.restore_job:
        await transition_stage(job_id, JobStage.discovered)
        await query.edit_message_text(f"↩ Restored to discovered (job {job_id[:8]}…)")
        return

    if callback_action == "shortlist" or (
        pending_action.action_type == ActionType.shortlist_job and not callback_action
    ):
        await transition_stage(job_id, JobStage.shortlisted)
        await query.edit_message_text(f"✓ Shortlisted (job {job_id[:8]}…)")
        return

    if callback_action == "skip" or pending_action.action_type == ActionType.skip_job:
        await transition_stage(job_id, JobStage.skipped, reason="user_skip")
        await query.edit_message_text(f"✗ Skipped (job {job_id[:8]}…)")
        return

    if callback_action == "archive" or pending_action.action_type == ActionType.archive_job:
        await transition_stage(job_id, JobStage.archived)
        await query.edit_message_text(f"📦 Archived (job {job_id[:8]}…)")
        return

    if callback_action == "pack" or pending_action.action_type == ActionType.generate_pack:
        await _handle_pack(query, job_id)
        return

    if callback_action == "apply_prompt":
        await _show_apply_prompt(query, job_id)
        return

    if callback_action == "apply_confirm" or pending_action.action_type == ActionType.mark_applied:
        await _confirm_apply(query, pending_action)
        return

    if callback_action == "snooze" or pending_action.action_type == ActionType.snooze_job:
        days = int(pending_action.payload.get("days", 3))
        await snooze_job(job_id, days=days)
        await query.edit_message_text(f"⏰ Snoozed {days} days.")
        return

    if callback_action == "unsnooze" or pending_action.action_type == ActionType.unsnooze_job:
        await unsnooze_job(job_id)
        await query.edit_message_text(f"🔔 Unsnoozed (job {job_id[:8]}…)")
        return

    if callback_action == "draft_outreach" or pending_action.action_type == ActionType.send_outreach:
        await _dispatch_outreach(query, pending_action)
        return

    if (
        callback_action == "reseed_confirm"
        or pending_action.action_type == ActionType.reseed_profile
    ):
        await _confirm_reseed(query)
        return

    await query.edit_message_text(
        f"Unknown action: {callback_action or pending_action.action_type}"
    )


async def _dispatch_legacy(query, action: str, payload: str) -> None:
    if action == "cancel":
        await resolve_pending_action(payload, outcome="cancelled")
        await query.edit_message_text("Cancelled.")
        return

    if action == "list_filter":
        selected_filter = _normalize_list_filter(payload)
        try:
            await query.edit_message_text(
                f"Selected: {selected_filter.replace('_', ' ').title()}",
                reply_markup=_list_filter_keyboard(selected_filter),
            )
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
        await _send_list_results(query.message.reply_text, selected_filter)
        await query.message.reply_text(
            f"Choose another list filter. Current: {selected_filter.replace('_', ' ').title()}",
            reply_markup=_list_filter_keyboard(selected_filter),
        )
        return

    if action in {"apply_confirm", "reseed_confirm"}:
        pending_action = await resolve_pending_action(payload, outcome="confirmed")
        if pending_action is None:
            await query.edit_message_text("❌ Action expired or already resolved.")
            return
        await _dispatch_pending(query, pending_action)
        return

    if action == "shortlist":
        await transition_stage(payload, JobStage.shortlisted)
        await query.edit_message_text(f"✓ Shortlisted (job {payload[:8]}…)")
        return

    if action == "skip":
        await transition_stage(payload, JobStage.skipped, reason="user_skip")
        await query.edit_message_text(f"✗ Skipped (job {payload[:8]}…)")
        return

    if action == "restore":
        await transition_stage(payload, JobStage.discovered)
        await query.edit_message_text(f"↩ Restored to discovered (job {payload[:8]}…)")
        return

    if action == "pack":
        await _handle_pack(query, payload)
        return

    if action == "apply":
        await _show_apply_prompt(query, payload)
        return

    if action == "snooze":
        await snooze_job(payload, days=3)
        await query.edit_message_text("⏰ Snoozed 3 days.")
        return

    if action == "sub_status":
        # payload = "<job_id>:<new_status_value>"
        job_id, _, new_status_str = payload.partition(":")
        _STATUS_LABELS = {
            "followup_1_sent": "✉ Follow-up 1 marked as sent",
            "followup_2_sent": "✉ Follow-up 2 marked as sent",
            "waiting_reply": "⏳ Marked as waiting for reply",
            "interviewing": "🎯 Moved to interviewing",
            "offer": "🎉 Offer received!",
            "rejected": "✗ Marked as rejected",
            "accepted": "✅ Accepted!",
            "declined": "✗ Declined",
        }
        try:
            new_status = SubmissionStatus(new_status_str)
            await update_submission_status(job_id, new_status)
            await query.edit_message_text(
                _STATUS_LABELS.get(new_status_str, f"Status → {new_status_str}")
            )
        except ValueError as exc:
            await query.edit_message_text(f"❌ {exc}")
        return

    await query.edit_message_text(f"Unknown action: {action}")


async def dispatch_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    query = update.callback_query
    if query is None:
        return

    try:
        await query.answer()
    except BadRequest as exc:
        message = str(exc).lower()
        if "query is too old" in message or "query id is invalid" in message:
            logger.info("callback_ack_skipped reason=stale_or_invalid_query")
        else:
            raise

    data: str = query.data or ""

    try:
        if ":" in data:
            action, _, payload = data.partition(":")
            await _dispatch_legacy(query, action, payload)
            return

        pending_action = await resolve_pending_action(data, outcome="confirmed")
        if pending_action is None:
            await query.edit_message_text(
                "❌ Action expired or already resolved. Request a fresh job card."
            )
            return

        await _dispatch_pending(query, pending_action)

    except ValueError as exc:
        await query.edit_message_text(f"❌ {exc}")
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise
