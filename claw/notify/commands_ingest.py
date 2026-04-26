from sqlalchemy import select
from telegram import Update
from telegram.ext import ContextTypes

from claw.ingest.url import ingest_url
from claw.models import Job, JobWorkflow, Score, UserProfile
from claw.notify import _compat
from claw.notify.commands_common import _auth
from claw.notify.formatting import _escape, job_card
from claw.notify.ui import _job_keyboard
from claw.scoring.rules import score_job


async def _score_and_store(job, profile) -> Score:
    breakdown = await score_job(job, profile)
    async with _compat.get_session()() as session:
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
    return breakdown


async def _show_ingested_job(msg, job) -> None:
    async with _compat.get_session()() as session:
        job_full = await session.get(Job, job.id)
        score_full = await session.scalar(select(Score).where(Score.job_id == job.id))
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job.id))

    card = job_card(job_full, score_full, wf)
    keyboard = await _job_keyboard(job.id, stage=wf.stage if wf else None)
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=keyboard)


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
        await msg.edit_text(
            f"Already tracked: {_escape(job.company)} — {_escape(job.title)}\nJob ID: `{job.id}`",
            parse_mode="MarkdownV2",
        )
        return

    async with _compat.get_session()() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await msg.edit_text("No profile found. Run /start first.")
        return

    breakdown = await _score_and_store(job, profile)
    await _show_ingested_job(msg, job)
    await _compat.log_event()("ingest", job_id=job.id, details={"url": url, "total": breakdown.total})


async def ingest_html_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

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

    async with _compat.get_session()() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
    if profile is None:
        await msg.edit_text("No profile. Run /start first.")
        return

    from claw.ingest.url import ingest_html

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

    await _score_and_store(job, profile)
    await _show_ingested_job(msg, job)
    await _compat.log_event()("ingest_html", job_id=job.id)
