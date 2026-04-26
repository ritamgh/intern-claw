import asyncio
import logging
from datetime import date, datetime
from functools import partial

from claw.ingest.url import _persist_extracted, canonicalize_url
from claw.models import Job
from claw.schemas import JobExtract
from claw.tracing import traceable

from .base import ScraperConfig
from .qualification import (
    ScraperStats,
    canonical_link_hash,
    existing_ok_link_hashes,
    qualify_scraped_job,
)

logger = logging.getLogger(__name__)

_MAX_JOBSPY_PAGES = 10
_existing_ok_link_hashes = existing_ok_link_hashes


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


def _list_or_empty(val: object) -> list[object]:
    if val is None:
        return []
    try:
        import math

        if isinstance(val, float) and math.isnan(val):
            return []
    except Exception:
        pass
    if isinstance(val, str):
        return [val]
    if isinstance(val, list):
        return val
    if isinstance(val, tuple):
        return list(val)
    if isinstance(val, set):
        return list(val)
    return []


def _jobspy_listing_url(row: dict) -> str:
    return _str_or_empty(row.get("job_url"))


def _jobspy_persist_url(row: dict) -> str:
    site = _str_or_empty(row.get("site")).lower()
    if site == "linkedin":
        direct_url = _str_or_empty(row.get("job_url_direct"))
        if direct_url:
            return direct_url
    return _jobspy_listing_url(row)


def _map_row_to_job_extract(row: dict) -> JobExtract:
    job_type = _list_or_empty(row.get("job_type"))
    internship_flag = any("intern" in str(t).lower() for t in job_type)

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
        link=_jobspy_persist_url(row),
        internship_flag=internship_flag,
        extracted_skills=[],
        posted_date=posted_date,
    )


@traceable(
    run_type="tool",
    name="scrapers.jobspy",
    process_inputs=lambda inputs: {
        "query": getattr(inputs.get("config"), "query", None),
        "location": getattr(inputs.get("config"), "location", None),
        "results_per_site": getattr(inputs.get("config"), "results_per_site", None),
        "jobspy_max_pages": getattr(inputs.get("config"), "jobspy_max_pages", None),
    },
    process_outputs=lambda output: {
        site: {"accepted": len(jobs)} for site, jobs in output.items()
    },
)
async def scrape_jobspy(
    config: ScraperConfig,
    *,
    profile: object | None = None,
    stats: ScraperStats | None = None,
) -> dict[str, list[tuple[Job, bool]]]:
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

    results: dict[str, list[tuple[Job, bool]]] = {site: [] for site in enabled_sites}
    seen_urls: set[str] = set()
    page_size = max(config.results_per_site, 1)

    for page in range(max(config.jobspy_max_pages, 1)):
        if all(len(results[site]) >= config.results_per_site for site in enabled_sites):
            break

        try:
            # python-jobspy is synchronous and can block for tens of seconds.
            scrape_call = partial(
                scrape_jobs,
                site_name=enabled_sites,
                search_term=config.query,
                location=config.location,
                results_wanted=page_size,
                offset=page * page_size,
                country_indeed=config.country_indeed or "usa",
                linkedin_fetch_description=config.linkedin_enabled,
                hours_old=config.jobspy_hours_old,
            )
            df = await asyncio.get_running_loop().run_in_executor(None, scrape_call)
        except Exception as exc:
            logger.error("jobspy scrape failed: %s", exc)
            break

        rows = [dict(row) for _, row in df.iterrows()]
        if not rows:
            break

        page_urls = [_jobspy_persist_url(row) for row in rows]
        existing_hashes = await _existing_ok_link_hashes(page_urls)

        for row in rows:
            site = str(row.get("site", "unknown"))
            if site in results and len(results[site]) >= config.results_per_site:
                continue

            url = _jobspy_persist_url(row)
            if not url:
                continue

            canonical_url = canonicalize_url(url)
            if canonical_url in seen_urls:
                continue
            seen_urls.add(canonical_url)

            if canonical_link_hash(canonical_url) in existing_hashes:
                logger.info("jobspy duplicate skipped for url=%s", canonical_url)
                continue

            try:
                original_ref = _jobspy_listing_url(row) or url
                extracted = _map_row_to_job_extract(row)
                job, is_new = await _persist_extracted(
                    extracted, html="", link=canonical_url, source=site, original_ref=original_ref
                )
                accepted = await qualify_scraped_job(
                    job,
                    is_new,
                    site=site,
                    profile=profile,
                    score_threshold=config.score_threshold,
                    stats=stats,
                )
                if accepted:
                    results.setdefault(site, []).append((job, True))
            except Exception as exc:
                logger.warning("Failed to persist jobspy job %s: %s", url[:80], exc)

    return results
