from rapidfuzz import fuzz
from sqlalchemy import or_, select
from telegram import Update
from telegram.ext import ContextTypes

from claw.models import Job, JobStage, JobWorkflow, Score, Submission, SubmissionStatus
from claw.notify import _compat
from claw.notify.commands_common import _auth
from claw.notify.formatting import job_card
from claw.notify.ui import (
    _LIST_FILTER_LABELS,
    _is_snoozed,
    _job_keyboard,
    _list_filter_keyboard,
    _lookup_list_card,
    _normalize_list_filter,
    _parse_edit_value,
    _send_job_surface,
    _send_list_results,
)
from claw.time_utils import utc_now

_FUZZY_LOOKUP_THRESHOLD = 70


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

    async with _compat.get_session()() as session:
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
    filter_arg = context.args[0] if context.args else None
    if filter_arg:
        normalized_filter = _normalize_list_filter(filter_arg)
        send_list_results = _compat._handler_attr("_send_list_results", _send_list_results)
        await send_list_results(update.message.reply_text, normalized_filter)
        await update.message.reply_text(
            f"Choose another list filter. Current: {_LIST_FILTER_LABELS[normalized_filter]}",
            reply_markup=_list_filter_keyboard(normalized_filter),
        )
        return

    await update.message.reply_text(
        "Choose a list filter.",
        reply_markup=_list_filter_keyboard(),
    )


async def _load_job_bundle(job_id: str):
    async with _compat.get_session()() as session:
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

    async with _compat.get_session()() as session:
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
    async with _compat.get_session()() as session:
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
        await _compat.unsnooze_job()(job_id)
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
        await _compat.update_job_field()(job_id, field, parsed_value)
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
        await _compat.append_submission_note()(job_id, note_text)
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
        await _compat.transition_stage()(job_id, JobStage.discovered)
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
        await _compat.update_submission_status()(job_id, new_status)
        await update.message.reply_text(f"✅ Status updated to {new_status_str}")
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}")
