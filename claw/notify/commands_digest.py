from sqlalchemy import func, or_, select
from telegram import Update
from telegram.ext import ContextTypes

from claw.models import FOLLOWUP_PENDING_STATUSES, Job, JobStage, JobWorkflow, Score, Submission
from claw.notify import _compat
from claw.notify.commands_common import _auth
from claw.notify.formatting import digest_card, followup_reminder_card
from claw.notify.ui import _is_snoozed, _submission_keyboard
from claw.time_utils import utc_now


async def followups_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    now = utc_now()
    async with _compat.get_session()() as session:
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

    async with _compat.get_session()() as session:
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
