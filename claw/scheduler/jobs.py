import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import func, select

from claw.config import settings
from claw.db import get_session
from claw.models import (
    FOLLOWUP_PENDING_STATUSES,
    Job,
    JobStage,
    JobWorkflow,
    Score,
    Submission,
)

logger = logging.getLogger(__name__)


async def _send_daily_digest(app) -> None:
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

    class _J:
        def __init__(self, job, score, wf):
            self.id = job.id
            self.company = job.company
            self.title = job.title
            self.link = job.link
            self.score = score

    from claw.notify.formatting import digest_card

    jobs = [_J(j, s, w) for j, s, w in shortlisted_rows]
    card = digest_card(jobs, followup_count=followup_count)
    try:
        await app.bot.send_message(
            chat_id=settings.telegram_allowed_user_id,
            text=card,
            parse_mode="MarkdownV2",
        )
        logger.info("Daily digest sent: %d shortlisted, %d followups", len(jobs), followup_count)
    except Exception:
        logger.exception("Failed to send daily digest")


async def _send_followup_reminders(app) -> None:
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
                .limit(5)
            )
        ).all()

    if not rows:
        return

    from claw.notify.formatting import followup_reminder_card

    for job, sub in rows:
        try:
            await app.bot.send_message(
                chat_id=settings.telegram_allowed_user_id,
                text=followup_reminder_card(job, sub),
                parse_mode="MarkdownV2",
            )
        except Exception:
            logger.exception("Failed to send follow-up reminder for job_id=%s", job.id)


async def _backup_db() -> None:
    """Nightly SQLite backup; keeps the last backup_keep_days files."""
    db_url = settings.database_url
    # Strip SQLAlchemy driver prefix: sqlite+aiosqlite:///./claw.db → ./claw.db
    db_path = db_url.split("///", 1)[-1]

    if not Path(db_path).exists():
        logger.warning("backup_db: database file not found at %s", db_path)
        return

    backup_dir = Path(settings.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    today = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y%m%d")
    dest = backup_dir / f"{today}.db"

    try:
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(str(dest))
        src.backup(dst)
        src.close()
        dst.close()
        logger.info("backup_db: saved %s", dest)
    except Exception:
        logger.exception("backup_db: backup failed")
        return

    # Prune oldest backups beyond keep window
    backups = sorted(backup_dir.glob("*.db"))
    for old in backups[: -settings.backup_keep_days]:
        try:
            old.unlink()
            logger.info("backup_db: pruned %s", old)
        except Exception:
            logger.warning("backup_db: could not prune %s", old)


async def _score_and_notify_new_jobs(new_jobs: list, app, notification_prefix: str) -> None:
    """Score a list of newly-ingested jobs and send a Telegram summary if any are notable."""
    from claw.models import UserProfile
    from claw.scoring.rules import score_job

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
    if profile is None:
        return

    notable: list[tuple[object, object]] = []
    for job in new_jobs:
        try:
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
            if breakdown.total >= settings.yc_score_notify_threshold:
                notable.append((job, breakdown))
        except Exception as exc:
            logger.warning("Failed to score job_id=%s: %s", job.id, exc)

    if not app:
        return

    count = len(new_jobs)
    if count == 0:
        return

    from claw.notify.formatting import _escape

    lines = [f"{notification_prefix} *{count} new job{'s' if count != 1 else ''} found\\!*"]
    for job, score in notable[:5]:
        lines.append(f"  ⭐ {score.total:.0f} — *{_escape(job.company)}* — {_escape(job.title)}")
    lines.append("_Use /list discovered to review_")

    try:
        await app.bot.send_message(
            chat_id=settings.telegram_allowed_user_id,
            text="\n".join(lines),
            parse_mode="MarkdownV2",
        )
    except Exception:
        logger.exception("Failed to send new-jobs notification")


async def _yc_ingest_scan(app) -> None:
    if not settings.yc_ingest_enabled:
        return

    from claw.ingest.scrapers.yc import scrape_yc_jobs

    logger.info("YC ingest scan starting")
    results = await scrape_yc_jobs(batch_size=settings.yc_batch_size)
    new_jobs = [job for job, is_new in results if is_new]
    logger.info("YC scan complete: %d new jobs", len(new_jobs))

    await _score_and_notify_new_jobs(new_jobs, app, "🤖 YC scan:")


async def _gmail_ingest_scan(app) -> None:
    if not settings.gmail_enabled:
        return

    from claw.ingest.scrapers.gmail import scrape_gmail_jobs

    logger.info("Gmail ingest scan starting")
    results = await scrape_gmail_jobs(
        credentials_file=settings.gmail_credentials_file,
        token_file=settings.gmail_token_file,
        label=settings.gmail_recruiter_label,
    )
    new_jobs = [job for job, is_new in results if is_new]
    logger.info("Gmail scan complete: %d new jobs", len(new_jobs))

    await _score_and_notify_new_jobs(new_jobs, app, "📬 Gmail scan:")


def build_scheduler(app) -> AsyncIOScheduler:
    tz = ZoneInfo(settings.timezone)
    hour, minute = (int(x) for x in settings.digest_time.split(":"))

    scheduler = AsyncIOScheduler(
        executors={"default": AsyncIOExecutor()},
        job_defaults={"max_instances": 1, "coalesce": True},
        timezone=tz,
    )

    # Daily digest at configured time (default 09:00 IST)
    scheduler.add_job(
        _send_daily_digest,
        trigger="cron",
        hour=hour,
        minute=minute,
        id="daily_digest",
        args=[app],
    )

    # Follow-up reminder every 4 hours
    scheduler.add_job(
        _send_followup_reminders,
        trigger="interval",
        hours=4,
        id="followup_scan",
        args=[app],
    )

    # YC/HN job scrape 3× per day: 09:30, 14:00, 20:00 local time
    scheduler.add_job(
        _yc_ingest_scan,
        trigger="cron",
        hour=9,
        minute=30,
        id="yc_ingest_0930",
        args=[app],
    )
    scheduler.add_job(
        _yc_ingest_scan,
        trigger="cron",
        hour=14,
        minute=0,
        id="yc_ingest_1400",
        args=[app],
    )
    scheduler.add_job(
        _yc_ingest_scan,
        trigger="cron",
        hour=20,
        minute=0,
        id="yc_ingest_2000",
        args=[app],
    )

    # Gmail scan every 2 hours (no-ops if gmail_enabled=false)
    scheduler.add_job(
        _gmail_ingest_scan,
        trigger="interval",
        hours=2,
        id="gmail_ingest",
        args=[app],
    )

    # Nightly database backup at 02:00 local time
    scheduler.add_job(
        _backup_db,
        trigger="cron",
        hour=2,
        minute=0,
        id="db_backup",
    )

    return scheduler
