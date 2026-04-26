import asyncio
import logging

from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from claw.generation.outreach import generate_outreach
from claw.generation.resume import generate_bullets, load_resume
from claw.generation.summary import generate_summary
from claw.models import ActionType, Job, JobStage, JobWorkflow, Submission, UserProfile
from claw.notify import _compat
from claw.notify.commands_common import _auth
from claw.notify.formatting import _escape, pack_card
from claw.notify.ui import _job_keyboard, _stage_value
from claw.schemas import GeneratedPack
from claw.time_utils import utc_now

logger = logging.getLogger(__name__)


async def pack_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /pack <job_id>")
        return

    job_id = context.args[0]
    msg = await update.message.reply_text("⏳ Generating pack…")

    async with _compat.get_session()() as session:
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
            await _compat.transition_stage()(job_id, JobStage.materials_ready)
    except ValueError as exc:
        await msg.edit_text(
            f"❌ Cannot mark pack ready: {exc}\n\nShortlist the job first with ✓ Shortlist."
        )
        return

    async with _compat.get_session()() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf:
            if wf.materials_ready_at is None:
                wf.materials_ready_at = utc_now()
            wf.notes = pack.model_dump_json()

    apply_keyboard = await _job_keyboard(job_id, stage=JobStage.materials_ready)
    card = pack_card(job, pack)
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=apply_keyboard)
    await _compat.log_event()("pack_generated", job_id=job_id)


async def apply_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /apply <job_id>")
        return

    job_id = context.args[0]
    async with _compat.get_session()() as session:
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

    action = await _compat.create_pending_action()(
        ActionType.mark_applied,
        {"job_id": job_id, "callback_action": "apply_confirm"},
    )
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
