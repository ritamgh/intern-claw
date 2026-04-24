import asyncio
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import func, or_, select

from claw.config import settings
from claw.db import get_session
from claw.ingest.scrapers import ScraperConfig, scrape_all_platforms
from claw.models import (
    FOLLOWUP_PENDING_STATUSES,
    Job,
    JobStage,
    JobWorkflow,
    Score,
    Submission,
)
from claw.time_utils import utc_now

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlatformIngestResult:
    status: str
    reason: str = ""
    total_new: int = 0
    total_scanned: int = 0


async def _send_daily_digest(app) -> None:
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
    now = utc_now()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Submission)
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


def _run_sqlite_backup(db_path: str, dest: Path, backup_keep_days: int) -> None:
    src = None
    dst = None
    try:
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(str(dest))
        src.backup(dst)
    finally:
        if src is not None:
            src.close()
        if dst is not None:
            dst.close()

    for old in sorted(dest.parent.glob("*.db"))[: -backup_keep_days]:
        old.unlink()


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

    today = utc_now().astimezone(ZoneInfo(settings.timezone)).strftime("%Y%m%d")
    dest = backup_dir / f"{today}.db"

    try:
        await asyncio.get_running_loop().run_in_executor(
            None,
            _run_sqlite_backup,
            db_path,
            dest,
            settings.backup_keep_days,
        )
        logger.info("backup_db: saved %s", dest)
    except Exception:
        logger.exception("backup_db: backup failed")
        return

    for old in sorted(backup_dir.glob("*.db"))[: -settings.backup_keep_days]:
        logger.info("backup_db: pruned %s", old)


async def _score_and_notify_new_jobs(
    new_jobs: list,
    app,
    notification_prefix: str,
    *,
    notable_threshold: float | None = None,
) -> None:
    """Score a list of newly-ingested jobs and send a Telegram summary if any are notable."""
    from claw.models import UserProfile
    from claw.scoring.rules import score_job

    threshold = (
        settings.yc_score_notify_threshold if notable_threshold is None else float(notable_threshold)
    )
    job_ids = [job.id for job in new_jobs]
    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        existing_score_ids = set()
        if job_ids:
            rows = await session.scalars(select(Score.job_id).where(Score.job_id.in_(job_ids)))
            existing_score_ids = set(rows.all())
    if profile is None:
        return

    jobs_to_score = [job for job in new_jobs if job.id not in existing_score_ids]
    notable: list[tuple[object, object]] = []
    for job in jobs_to_score:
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
            if breakdown.total >= threshold:
                notable.append((job, breakdown))
        except Exception as exc:
            logger.warning("Failed to score job_id=%s: %s", job.id, exc)

    if not app:
        return

    count = len(jobs_to_score)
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


async def _platform_ingest_job(app) -> PlatformIngestResult:
    if not settings.platform_ingest_enabled:
        logger.info("platform_ingest: disabled, skipping")
        return PlatformIngestResult(status="skipped", reason="disabled")

    from claw.models import UserProfile

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
    if profile is None:
        logger.warning("platform_ingest: no UserProfile found, skipping")
        return PlatformIngestResult(status="skipped", reason="no_profile")

    config = ScraperConfig.merged_for_profile(profile)

    logger.info(
        "Platform ingest starting with query=%r location=%r", config.query, config.location
    )
    all_results = await scrape_all_platforms(config)

    new_jobs = [job for jobs in all_results.values() for job, is_new in jobs if is_new]
    await _score_and_notify_new_jobs(
        new_jobs,
        app,
        "🌐 Platform scan:",
        notable_threshold=config.score_threshold,
    )

    now_ist = utc_now().astimezone(ZoneInfo(settings.timezone)).strftime("%H:%M IST")
    lines = [f"Platform Scrape — {now_ist}"]
    total_new = 0
    total_scanned = 0
    for site, jobs_list in all_results.items():
        n_new = sum(1 for _, is_new in jobs_list if is_new)
        n_total = len(jobs_list)
        total_new += n_new
        total_scanned += n_total
        lines.append(f"{site.capitalize():<10} → {n_new:>2} new  ({n_total} scanned)")

    lines.append("")
    lines.append(f"{total_new} new jobs added — /top to view ranked results")

    if app:
        try:
            await app.bot.send_message(
                chat_id=settings.telegram_allowed_user_id,
                text="\n".join(lines),
            )
        except Exception:
            logger.exception("Failed to send platform ingest summary")

    return PlatformIngestResult(
        status="completed",
        total_new=total_new,
        total_scanned=total_scanned,
    )


def build_scheduler(app) -> AsyncIOScheduler:
    tz = ZoneInfo(settings.timezone)
    hour, minute = (int(x) for x in settings.digest_time.split(":", maxsplit=1))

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

    # Platform scraper 3× per day: 09:45, 14:30, 20:30 local time
    scheduler.add_job(
        _platform_ingest_job,
        trigger="cron",
        hour=9,
        minute=45,
        id="platform_ingest_0945",
        args=[app],
    )
    scheduler.add_job(
        _platform_ingest_job,
        trigger="cron",
        hour=14,
        minute=30,
        id="platform_ingest_1430",
        args=[app],
    )
    scheduler.add_job(
        _platform_ingest_job,
        trigger="cron",
        hour=20,
        minute=30,
        id="platform_ingest_2030",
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
