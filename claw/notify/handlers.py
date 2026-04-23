import logging
from datetime import datetime

import yaml
from sqlalchemy import func, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from claw.config import settings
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
    digest_card,
    followup_reminder_card,
    job_card,
    materials_ready_card,
    profile_card,
    submission_card,
)
from claw.schemas import ProfileData, parse_generated_pack
from claw.scoring.rules import score_job
from claw.tracker.service import (
    create_pending_action,
    log_event,
    transition_stage,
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


async def _send_list_results(reply_text, filter_arg: str) -> None:
    normalized_filter = _normalize_list_filter(filter_arg)
    post_submit_filters = {s.value for s in SubmissionStatus}
    pre_submit_stages = {s.value for s in JobStage}

    async with get_session() as session:
        if normalized_filter in post_submit_filters:
            rows = (
                await session.execute(
                    select(Job, Submission)
                    .join(Submission, Submission.job_id == Job.id)
                    .where(Submission.status == normalized_filter)
                    .order_by(Submission.applied_at.desc())
                    .limit(10)
                )
            ).all()
            if not rows:
                await reply_text(f"No jobs with status '{normalized_filter}'.")
                return
            for job, sub in rows:
                status_val = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
                keyboard = _submission_keyboard(job.id, status_val)
                await reply_text(
                    submission_card(job, sub),
                    parse_mode="MarkdownV2",
                    reply_markup=keyboard,
                )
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
            keyboard = _job_keyboard(job.id, stage=wf.stage if wf else stage)
            if stage == JobStage.materials_ready.value:
                saved_pack = parse_generated_pack(wf.notes if wf else None)
                if saved_pack is not None:
                    await reply_text(
                        materials_ready_card(job, score, wf, saved_pack),
                        parse_mode="MarkdownV2",
                        reply_markup=keyboard,
                    )
                    continue
            await reply_text(
                job_card(job, score, wf), parse_mode="MarkdownV2", reply_markup=keyboard
            )


def _submission_keyboard(job_id: str, status: str) -> InlineKeyboardMarkup | None:
    """Return action buttons for a submission card based on current status."""
    if status == "submitted":
        return InlineKeyboardMarkup(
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
    if status == "waiting_reply":
        return InlineKeyboardMarkup(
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
    if status == "followup_1_sent":
        return InlineKeyboardMarkup(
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
    if status == "followup_2_sent":
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✓ Interviewing", callback_data=f"sub_status:{job_id}:interviewing"
                    ),
                    InlineKeyboardButton(
                        "✗ Rejected", callback_data=f"sub_status:{job_id}:rejected"
                    ),
                ]
            ]
        )
    if status == "interviewing":
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🎉 Offer!", callback_data=f"sub_status:{job_id}:offer"),
                    InlineKeyboardButton(
                        "✗ Rejected", callback_data=f"sub_status:{job_id}:rejected"
                    ),
                ]
            ]
        )
    if status == "offer":
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✓ Accept", callback_data=f"sub_status:{job_id}:accepted"),
                    InlineKeyboardButton(
                        "✗ Decline", callback_data=f"sub_status:{job_id}:declined"
                    ),
                ]
            ]
        )
    return None  # terminal: rejected / accepted / declined


def _job_keyboard(job_id: str, *, stage: JobStage | str | None) -> InlineKeyboardMarkup:
    stage_value = _stage_value(stage)

    if stage_value == JobStage.skipped.value:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("↩ Restore", callback_data=f"restore:{job_id}"),
                ]
            ]
        )

    if stage_value == JobStage.discovered.value:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✓ Shortlist", callback_data=f"shortlist:{job_id}"),
                    InlineKeyboardButton("✗ Skip", callback_data=f"skip:{job_id}"),
                ],
                [InlineKeyboardButton("⏰ Snooze 3d", callback_data=f"snooze:{job_id}")],
            ]
        )

    if stage_value == JobStage.shortlisted.value:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✉ Draft Pack", callback_data=f"pack:{job_id}"),
                    InlineKeyboardButton("✗ Skip", callback_data=f"skip:{job_id}"),
                ],
                [InlineKeyboardButton("⏰ Snooze 3d", callback_data=f"snooze:{job_id}")],
            ]
        )

    if stage_value == JobStage.materials_ready.value:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✉ Draft Pack", callback_data=f"pack:{job_id}"),
                    InlineKeyboardButton("📝 Mark Applied", callback_data=f"apply:{job_id}"),
                ],
                [InlineKeyboardButton("⏰ Snooze 3d", callback_data=f"snooze:{job_id}")],
            ]
        )

    return InlineKeyboardMarkup([])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        # Seed from YAML
        try:
            with open("resume/master_resume.yaml") as f:
                data = yaml.safe_load(f)
            p = ProfileData(**data)
            async with get_session() as session:
                new_profile = UserProfile(**p.model_dump())
                session.add(new_profile)
            await update.message.reply_text("Profile seeded from master_resume.yaml ✅")
        except FileNotFoundError:
            await update.message.reply_text(
                "No resume/master_resume.yaml found. Create it first, then run /start again."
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
    keyboard = _job_keyboard(job.id, stage=wf.stage if wf else None)
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=keyboard)
    await log_event("ingest", job_id=job.id, details={"url": url, "total": breakdown.total})


async def top_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    n = int(context.args[0]) if context.args else 5
    now = datetime.utcnow()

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
        keyboard = _job_keyboard(job.id, stage=wf.stage if wf else None)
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
    keyboard = _job_keyboard(job.id, stage=wf.stage if wf else None)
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
                wf.materials_ready_at = datetime.utcnow()
            wf.notes = pack.model_dump_json()

    apply_keyboard = _job_keyboard(job_id, stage=JobStage.materials_ready)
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
    now = datetime.utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Submission)
                .join(Submission, Submission.job_id == Job.id)
                .where(
                    Submission.follow_up_due.is_not(None),
                    Submission.follow_up_due <= now,
                    Submission.status.in_(FOLLOWUP_PENDING_STATUSES),
                )
                .order_by(Submission.follow_up_due.asc())
                .limit(10)
            )
        ).all()

    if not rows:
        await update.message.reply_text("No follow-ups due. You're all caught up ✅")
        return

    for job, sub in rows:
        status_val = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
        keyboard = _submission_keyboard(job.id, status_val)
        await update.message.reply_text(
            followup_reminder_card(job, sub),
            parse_mode="MarkdownV2",
            reply_markup=keyboard,
        )


async def digest_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    now = datetime.utcnow()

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
                select(func.count(Submission.id)).where(
                    Submission.follow_up_due.is_not(None),
                    Submission.follow_up_due <= now,
                    Submission.status.in_(FOLLOWUP_PENDING_STATUSES),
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
