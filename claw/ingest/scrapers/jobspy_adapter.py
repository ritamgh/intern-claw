import asyncio
import logging
from datetime import date, datetime
from functools import partial

from claw.ingest.url import _persist_extracted
from claw.models import Job
from claw.schemas import JobExtract

from .base import ScraperConfig

logger = logging.getLogger(__name__)


def _str_or_empty(val: object) -> str:
    if val is None:
        return ""
    try:
        import math

        if isinstance(val, float) and math.isnan(val):
            return ""
    except Exception:
        pass
    return str(val)


def _map_row_to_job_extract(row: dict) -> JobExtract:
    job_type = row.get("job_type") or []
    if isinstance(job_type, str):
        job_type = [job_type]
    internship_flag = any("intern" in str(t).lower() for t in (job_type or []))

    posted_date: str | None = None
    raw_date = row.get("date_posted")
    if raw_date is not None:
        if isinstance(raw_date, (datetime, date)):
            posted_date = raw_date.strftime("%Y-%m-%d")
        elif isinstance(raw_date, str) and raw_date:
            posted_date = raw_date

    return JobExtract(
        company=_str_or_empty(row.get("company")),
        title=_str_or_empty(row.get("title")),
        description=_str_or_empty(row.get("description")),
        location=_str_or_empty(row.get("location")),
        link=_str_or_empty(row.get("job_url")),
        internship_flag=internship_flag,
        extracted_skills=[],
        posted_date=posted_date,
    )


async def scrape_jobspy(config: ScraperConfig) -> dict[str, list[tuple[Job, bool]]]:
    """
    Scrape LinkedIn, Indeed, and/or Glassdoor via python-jobspy.
    Returns results grouped by site name.
    """
    from jobspy import scrape_jobs

    enabled_sites = []
    if config.linkedin_enabled:
        enabled_sites.append("linkedin")
    if config.indeed_enabled:
        enabled_sites.append("indeed")
    if config.glassdoor_enabled:
        enabled_sites.append("glassdoor")

    if not enabled_sites:
        return {}

    try:
        # python-jobspy is synchronous and can block for tens of seconds.
        scrape_call = partial(
            scrape_jobs,
            site_name=enabled_sites,
            search_term=config.query,
            location=config.location,
            results_wanted=config.results_per_site,
        )
        df = await asyncio.get_running_loop().run_in_executor(None, scrape_call)
    except Exception as exc:
        logger.error("jobspy scrape failed: %s", exc)
        return {}

    results: dict[str, list[tuple[Job, bool]]] = {site: [] for site in enabled_sites}

    for _, row in df.iterrows():
        site = str(row.get("site", "unknown"))
        url = _str_or_empty(row.get("job_url"))
        if not url:
            continue
        try:
            extracted = _map_row_to_job_extract(dict(row))
            job, is_new = await _persist_extracted(
                extracted, html="", link=url, source=site, original_ref=url
            )
            results.setdefault(site, []).append((job, is_new))
        except Exception as exc:
            logger.warning("Failed to persist jobspy job %s: %s", url[:80], exc)

    return results
