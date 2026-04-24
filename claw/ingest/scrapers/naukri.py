import logging
from datetime import datetime

import httpx

from claw.ingest.url import _persist_extracted
from claw.models import Job
from claw.schemas import JobExtract

from .base import ScraperConfig

logger = logging.getLogger(__name__)

_NAUKRI_SEARCH_URL = "https://www.naukri.com/jobapi/v4/search"
_NAUKRI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Appid": "109",
    "Systemid": "Naukri",
    "Accept": "application/json",
}
_INTERN_SIGNALS = {"intern", "internship", "trainee", "fresher", "entry level"}
_SENIOR_SIGNALS = {
    "senior",
    "staff",
    "principal",
    "lead",
    "manager",
    "director",
    "head of",
    "vp ",
    "vp,",
    "vice president",
}


def _is_relevant_title(title: str) -> bool:
    lowered = title.lower()
    return not any(signal in lowered for signal in _SENIOR_SIGNALS)


def _parse_job(raw: dict) -> JobExtract:
    title: str = raw.get("jobTitle", "")
    company: str = raw.get("companyName", "")
    description: str = raw.get("jobDescription", "") or ""
    url: str = raw.get("jdURL", "")

    location = ""
    for ph in raw.get("placeholders", []):
        if ph.get("label", "").lower() == "location":
            location = ph.get("value", "")
            break

    internship_flag = any(s in title.lower() for s in _INTERN_SIGNALS)

    posted_date: str | None = None
    raw_date = raw.get("jobPostingDate", "")
    if raw_date:
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d %b %Y"):
            try:
                posted_date = datetime.strptime(raw_date, fmt).strftime("%Y-%m-%d")
                break
            except ValueError:
                continue

    return JobExtract(
        company=company,
        title=title,
        description=description,
        location=location,
        link=url,
        internship_flag=internship_flag,
        extracted_skills=[],
        posted_date=posted_date,
    )


async def scrape_naukri(config: ScraperConfig) -> list[tuple[Job, bool]]:
    """Scrape Naukri.com via its internal JSON search API."""
    params = {
        "noOfResults": config.results_per_site,
        "urlType": "search_by_key_loc",
        "searchType": "adv",
        "keyword": config.query,
        "location": config.location,
        "k": config.query,
        "l": config.location,
    }

    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(_NAUKRI_SEARCH_URL, params=params, headers=_NAUKRI_HEADERS)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.error("Naukri scrape failed: %s", exc)
        return []

    job_list = data.get("jobDetails", [])
    results: list[tuple[Job, bool]] = []

    for raw in job_list:
        title = str(raw.get("jobTitle", "") or "")
        if not _is_relevant_title(title):
            logger.debug("Naukri: skipping senior role: %s", title[:80])
            continue
        url = raw.get("jdURL", "")
        if not url:
            continue
        try:
            extracted = _parse_job(raw)
            job, is_new = await _persist_extracted(
                extracted, html="", link=url, source="naukri", original_ref=url
            )
            results.append((job, is_new))
        except Exception as exc:
            logger.warning("Failed to persist Naukri job %s: %s", url[:80], exc)

    return results
