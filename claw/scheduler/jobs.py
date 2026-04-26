import asyncio
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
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
from claw.tracing import model_summary, traceable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlatformIngestResult:
    status: str
    reason: str = ""
    total_new: int = 0
    total_scanned: int = 0
    low_score_suppressed: int = 0
    duplicates_suppressed: int = 0


@dataclass(frozen=True)
class ScraperCleanupResult:
    low_score: int = 0
    duplicates: int = 0


_SCRAPER_SOURCES = {"yc", "linkedin", "indeed", "glassdoor", "naukri", "platform"}


def _trace_scheduler_inputs(inputs: dict[str, object]) -> dict[str, object]:
    return {"job": inputs.get("name")}


def _trace_scheduler_outputs(output: object) -> dict[str, object]:
    if hasattr(output, "__dataclass_fields__"):
        return output.__dict__
    return {"result_type": type(output).__name__}


def _trace_score_notify_inputs(inputs: dict[str, object]) -> dict[str, object]:
    new_jobs = inputs.get("new_jobs") or []
    return {
        "new_job_count": len(new_jobs) if isinstance(new_jobs, list) else None,
        "jobs": [model_summary(job) for job in new_jobs[:10]] if isinstance(new_jobs, list) else [],
        "notification_prefix": inputs.get("notification_prefix"),
        "notable_threshold": inputs.get("notable_threshold"),
    }


@traceable(
    run_type="chain",
    name="scheduler.job",
    process_inputs=_trace_scheduler_inputs,
    process_outputs=_trace_scheduler_outputs,
)
async def _logged_scheduler_job(name: str, callback: Callable[..., Awaitable[object]], *args) -> object:
    started = time.perf_counter()
    logger.info("scheduler_job_start job=%s", name)
    try:
        result = await callback(*args)
    except Exception:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.exception("scheduler_job_failed job=%s elapsed_ms=%d", name, elapsed_ms)
        raise
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info("scheduler_job_done job=%s elapsed_ms=%d result=%r", name, elapsed_ms, result)
    return result


@traceable(run_type="chain", name="scheduler.daily_digest")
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


@traceable(run_type="chain", name="scheduler.followup_scan")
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


@traceable(run_type="tool", name="scheduler.db_backup")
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


@traceable(
    run_type="chain",
    name="scheduler.score_and_notify_new_jobs",
    process_inputs=_trace_score_notify_inputs,
    process_outputs=lambda _output: {},
)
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
        existing_scores = {}
        if job_ids:
            rows = await session.scalars(select(Score).where(Score.job_id.in_(job_ids)))
            existing_scores = {score.job_id: score for score in rows.all()}
    if profile is None:
        return

    jobs_to_score = [job for job in new_jobs if job.id not in existing_scores]
    notable: list[tuple[object, object]] = []
    for job in new_jobs:
        existing_score = existing_scores.get(job.id)
        if existing_score is not None and existing_score.total >= threshold:
            notable.append((job, existing_score))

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


@traceable(run_type="tool", name="scheduler.scraper_cleanup")
async def _suppress_discovered_scraper_noise(score_threshold: float) -> ScraperCleanupResult:
    """Move low-scoring or duplicate scraper rows out of discovered."""
    async with get_session() as session:
        low_score_rows = (
            await session.execute(
                select(JobWorkflow)
                .join(Job, Job.id == JobWorkflow.job_id)
                .join(Score, Score.job_id == Job.id)
                .where(
                    Job.source.in_(_SCRAPER_SOURCES),
                    JobWorkflow.stage == JobStage.discovered,
                    Score.total < float(score_threshold),
                )
            )
        ).scalars().all()

        for wf in low_score_rows:
            wf.stage = JobStage.skipped
            wf.skipped_reason = f"score_below_threshold_cleanup:<{float(score_threshold):.2f}"

        discovered_rows = (
            await session.execute(
                select(Job, Score, JobWorkflow)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Score, Score.job_id == Job.id)
                .where(
                    Job.source.in_(_SCRAPER_SOURCES),
                    JobWorkflow.stage == JobStage.discovered,
                    Job.dedupe_fingerprint.is_not(None),
                )
                .order_by(Job.dedupe_fingerprint.asc(), Job.created_at.asc(), Job.id.asc())
            )
        ).all()

        by_fingerprint: dict[str, list[tuple[Job, Score | None, JobWorkflow]]] = {}
        for job, score, wf in discovered_rows:
            by_fingerprint.setdefault(job.dedupe_fingerprint, []).append((job, score, wf))

        duplicate_count = 0
        for rows in by_fingerprint.values():
            if len(rows) <= 1:
                continue

            def sort_key(row: tuple[Job, Score | None, JobWorkflow]) -> tuple[float, object, str]:
                job, score, _wf = row
                return (score.total if score is not None else -1.0, job.created_at, job.id)

            winner = max(rows, key=sort_key)
            winner_id = winner[0].id
            for job, _score, wf in rows:
                if job.id == winner_id:
                    continue
                wf.stage = JobStage.skipped
                wf.skipped_reason = f"duplicate_scraper_fingerprint:{winner_id}"
                duplicate_count += 1

    if low_score_rows or duplicate_count:
        logger.info(
            "scraper cleanup: suppressed low_score=%d duplicates=%d",
            len(low_score_rows),
            duplicate_count,
        )
    return ScraperCleanupResult(low_score=len(low_score_rows), duplicates=duplicate_count)


@traceable(run_type="chain", name="scheduler.gmail_ingest")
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


@traceable(run_type="chain", name="scheduler.platform_ingest")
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

    logger.info("Scraper ingest starting with query=%r location=%r", config.query, config.location)
    all_results = await scrape_all_platforms(config, profile=profile)

    new_jobs = [job for jobs in all_results.values() for job, is_new in jobs if is_new]
    await _score_and_notify_new_jobs(
        new_jobs,
        app,
        "🌐 Scraper scan:",
        notable_threshold=config.score_threshold,
    )
    cleanup = await _suppress_discovered_scraper_noise(config.score_threshold)

    now_ist = utc_now().astimezone(ZoneInfo(settings.timezone)).strftime("%H:%M IST")
    lines = [f"Scraper Run — {now_ist}"]
    total_new = 0
    total_scanned = 0
    stats = getattr(all_results, "stats", None)
    for site, jobs_list in all_results.items():
        n_new = sum(1 for _, is_new in jobs_list if is_new)
        n_total = stats.site_total(site) if stats is not None else len(jobs_list)
        total_new += n_new
        total_scanned += n_total
        label = "YC" if site == "yc" else site.capitalize()
        lines.append(f"{label:<10} → {n_new:>2} new  ({n_total} scanned)")

    lines.append("")
    if stats is not None:
        skipped_low = stats.total("skipped_low_score")
        deleted_low = stats.total("deleted_low_score")
        not_scored = stats.total("not_scored")
        pre_filtered = stats.total("pre_filtered")
        signaled = stats.total("signaled")
        duplicates = stats.total("duplicates")
        if skipped_low or deleted_low or not_scored or pre_filtered or signaled or duplicates:
            lines.append(
                f"Skipped: {skipped_low} below-threshold, {deleted_low} low-score removed, "
                f"{pre_filtered} pre-filtered, {not_scored} not scored, "
                f"{signaled} signaled, {duplicates} duplicates"
            )
    if cleanup.low_score or cleanup.duplicates:
        lines.append(
            f"Cleaned discovered: {cleanup.low_score} below-threshold, "
            f"{cleanup.duplicates} duplicate"
            f"{'s' if cleanup.duplicates != 1 else ''}"
        )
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
        low_score_suppressed=cleanup.low_score,
        duplicates_suppressed=cleanup.duplicates,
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
        _logged_scheduler_job,
        trigger="cron",
        hour=hour,
        minute=minute,
        id="daily_digest",
        args=["daily_digest", _send_daily_digest, app],
    )

    # Follow-up reminder every 4 hours
    scheduler.add_job(
        _logged_scheduler_job,
        trigger="interval",
        hours=4,
        id="followup_scan",
        args=["followup_scan", _send_followup_reminders, app],
    )

    # Gmail scan every 2 hours (no-ops if gmail_enabled=false)
    scheduler.add_job(
        _logged_scheduler_job,
        trigger="interval",
        hours=2,
        id="gmail_ingest",
        args=["gmail_ingest", _gmail_ingest_scan, app],
    )

    # Scrapers 3× per day: 09:45, 14:30, 20:30 local time
    scheduler.add_job(
        _logged_scheduler_job,
        trigger="cron",
        hour=9,
        minute=45,
        id="platform_ingest_0945",
        args=["platform_ingest_0945", _platform_ingest_job, app],
    )
    scheduler.add_job(
        _logged_scheduler_job,
        trigger="cron",
        hour=14,
        minute=30,
        id="platform_ingest_1430",
        args=["platform_ingest_1430", _platform_ingest_job, app],
    )
    scheduler.add_job(
        _logged_scheduler_job,
        trigger="cron",
        hour=20,
        minute=30,
        id="platform_ingest_2030",
        args=["platform_ingest_2030", _platform_ingest_job, app],
    )

    # Nightly database backup at 02:00 local time
    scheduler.add_job(
        _logged_scheduler_job,
        trigger="cron",
        hour=2,
        minute=0,
        id="db_backup",
        args=["db_backup", _backup_db],
    )

    return scheduler
