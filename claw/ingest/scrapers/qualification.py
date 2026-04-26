import logging
from dataclasses import dataclass, field

from sqlalchemy import delete, select

from claw.db import get_session
from claw.ingest.url import _link_hash, canonicalize_url
from claw.models import Job, JobStage, JobWorkflow, ParseStatus, Score
from claw.scoring.rules import score_job

logger = logging.getLogger(__name__)

@dataclass
class ScraperStats:
    accepted: dict[str, int] = field(default_factory=dict)
    duplicates: dict[str, int] = field(default_factory=dict)
    skipped_low_score: dict[str, int] = field(default_factory=dict)
    deleted_low_score: dict[str, int] = field(default_factory=dict)
    not_scored: dict[str, int] = field(default_factory=dict)
    pre_filtered: dict[str, int] = field(default_factory=dict)
    signaled: dict[str, int] = field(default_factory=dict)

    def inc(self, site: str, bucket: str) -> None:
        values = getattr(self, bucket)
        values[site] = values.get(site, 0) + 1

    def total(self, bucket: str) -> int:
        return sum(getattr(self, bucket).values())

    def site_total(self, site: str) -> int:
        return (
            self.accepted.get(site, 0)
            + self.duplicates.get(site, 0)
            + self.skipped_low_score.get(site, 0)
            + self.deleted_low_score.get(site, 0)
            + self.not_scored.get(site, 0)
            + self.pre_filtered.get(site, 0)
            + self.signaled.get(site, 0)
        )


class ScraperResults(dict):
    def __init__(self, *args, stats: ScraperStats | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.stats = stats or ScraperStats()


async def existing_ok_link_hashes(urls: list[str]) -> set[str]:
    link_hashes = {_link_hash(canonicalize_url(url)) for url in urls if url}
    if not link_hashes:
        return set()

    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job.canonical_link_hash).where(
                    Job.canonical_link_hash.in_(link_hashes),
                    Job.parse_status == ParseStatus.ok,
                )
            )
        ).scalars().all()

    return set(rows)


def canonical_link_hash(url: str) -> str:
    return _link_hash(canonicalize_url(url))


async def _persist_score(job_id: str, breakdown) -> None:
    async with get_session() as session:
        existing = await session.scalar(select(Score).where(Score.job_id == job_id))
        if existing is not None:
            existing.skill_match = breakdown.skill_match
            existing.preference = breakdown.preference
            existing.internship_suitability = breakdown.internship_suitability
            existing.ease_of_application = breakdown.ease_of_application
            existing.freshness = breakdown.freshness
            existing.referral_potential = breakdown.referral_potential
            existing.total = breakdown.total
            existing.reasoning = breakdown.reasoning
            return
        session.add(
            Score(
                job_id=job_id,
                skill_match=breakdown.skill_match,
                preference=breakdown.preference,
                internship_suitability=breakdown.internship_suitability,
                ease_of_application=breakdown.ease_of_application,
                freshness=breakdown.freshness,
                referral_potential=breakdown.referral_potential,
                total=breakdown.total,
                reasoning=breakdown.reasoning,
            )
        )


async def _set_workflow_stage(job_id: str, stage: JobStage, reason: str = "") -> None:
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf is None:
            wf = JobWorkflow(job_id=job_id)
            session.add(wf)
        wf.stage = stage
        wf.skipped_reason = reason


async def _delete_new_job(job_id: str) -> None:
    async with get_session() as session:
        await session.execute(delete(Score).where(Score.job_id == job_id))
        await session.execute(delete(JobWorkflow).where(JobWorkflow.job_id == job_id))
        await session.execute(delete(Job).where(Job.id == job_id))


def _pre_score_unusable_reason(job: Job) -> str:
    company = (job.company or "").strip()
    title = (job.title or "").strip()
    if not company or not title or company.casefold() == "unknown" or title.casefold() == "unknown":
        return "blank_company_or_title"

    return ""


def _scraper_signals(job: Job) -> list[str]:
    title_lower = (job.title or "").casefold()
    senior_signals = (
        "senior",
        "staff",
        "principal",
        "lead",
        "engineering manager",
        "manager",
        "director",
        "head of",
        "vp ",
        "vp,",
        "vice president",
    )
    signals = []
    if any(signal in title_lower for signal in senior_signals):
        signals.append("title_has_senior_or_manager_signal")
    return signals


async def _append_scraper_signals(job_id: str, signals: list[str]) -> None:
    if not signals:
        return
    async with get_session() as session:
        job = await session.get(Job, job_id)
        if job is None:
            return
        metadata = dict(job.source_metadata or {})
        existing = list(metadata.get("scraper_signals") or [])
        for signal in signals:
            if signal not in existing:
                existing.append(signal)
        metadata["scraper_signals"] = existing
        job.source_metadata = metadata


async def qualify_scraped_job(
    job: Job,
    is_new: bool,
    *,
    site: str,
    profile: object | None,
    score_threshold: float,
    stats: ScraperStats | None = None,
) -> bool:
    """
    Return True only when a scraped job should count toward the accepted source limit.
    """
    if stats is not None and not is_new:
        stats.inc(site, "duplicates")
    if not is_new:
        return False

    if profile is None:
        if stats is not None:
            stats.inc(site, "accepted")
        return True

    unusable_reason = _pre_score_unusable_reason(job)
    if unusable_reason:
        logger.info("pre-score filtered scraped job_id=%s reason=%s", job.id, unusable_reason)
        await _delete_new_job(job.id)
        if stats is not None:
            stats.inc(site, "pre_filtered")
        return False

    signals = _scraper_signals(job)
    if signals:
        logger.info("scraper signals for job_id=%s signals=%s", job.id, signals)
        await _append_scraper_signals(job.id, signals)
        for signal in signals:
            metadata = dict(job.source_metadata or {})
            existing = list(metadata.get("scraper_signals") or [])
            if signal not in existing:
                existing.append(signal)
            metadata["scraper_signals"] = existing
            job.source_metadata = metadata
        if stats is not None:
            stats.inc(site, "signaled")

    try:
        breakdown = await score_job(job, profile)
    except Exception as exc:
        logger.warning("Failed to score scraped job_id=%s: %s", job.id, exc)
        await _set_workflow_stage(job.id, JobStage.not_scored, reason="score_failed")
        if stats is not None:
            stats.inc(site, "not_scored")
        return False

    await _persist_score(job.id, breakdown)
    if breakdown.total >= score_threshold:
        if stats is not None:
            stats.inc(site, "accepted")
        return True

    await _set_workflow_stage(
        job.id,
        JobStage.skipped,
        reason=f"score_below_threshold:{breakdown.total:.2f}<{score_threshold:.2f}",
    )
    if stats is not None:
        stats.inc(site, "skipped_low_score")
    return False
