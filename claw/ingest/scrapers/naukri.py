import logging
import re
from datetime import datetime

import httpx

from claw.ingest.url import _persist_extracted
from claw.models import Job
from claw.schemas import JobExtract
from claw.tracing import traceable

from .base import ScraperConfig
from .qualification import ScraperStats, qualify_scraped_job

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
_MAX_NAUKRI_TERMS = 6


def _naukri_search_terms(query: str) -> list[str]:
    terms = [
        term.strip()
        for term in re.split(r"\s+\bOR\b\s+|[,|]", query, flags=re.IGNORECASE)
    ]
    if not terms:
        terms = [query.strip()]

    cleaned: list[str] = []
    for term in terms:
        normalized = re.sub(r"\s+", " ", term).strip(" '\"")
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
        if len(cleaned) >= _MAX_NAUKRI_TERMS:
            break
    return cleaned or ["software intern"]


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


@traceable(
    run_type="tool",
    name="scrapers.naukri",
    process_inputs=lambda inputs: {
        "query": getattr(inputs.get("config"), "query", None),
        "location": getattr(inputs.get("config"), "location", None),
        "results_per_site": getattr(inputs.get("config"), "results_per_site", None),
    },
    process_outputs=lambda output: {"accepted": len(output)},
)
async def scrape_naukri(
    config: ScraperConfig,
    *,
    profile: object | None = None,
    stats: ScraperStats | None = None,
) -> list[tuple[Job, bool]]:
    """Scrape Naukri.com via its internal JSON search API."""
    results: list[tuple[Job, bool]] = []
    seen_urls: set[str] = set()

    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            for term in _naukri_search_terms(config.query):
                params = {
                    "noOfResults": max(config.results_per_site * 3, config.results_per_site),
                    "urlType": "search_by_key_loc",
                    "searchType": "adv",
                    "keyword": term,
                    "location": config.location,
                    "k": term,
                    "l": config.location,
                }
                try:
                    resp = await client.get(
                        _NAUKRI_SEARCH_URL, params=params, headers=_NAUKRI_HEADERS
                    )
                    resp.raise_for_status()
                    data = resp.json()
                except httpx.HTTPStatusError as exc:
                    logger.warning("Naukri search failed for %r: %s", term, exc)
                    continue
                except Exception as exc:
                    logger.warning("Naukri search failed for %r: %s", term, exc)
                    continue

                for raw in data.get("jobDetails", []):
                    title = str(raw.get("jobTitle", "") or "")
                    if not _is_relevant_title(title):
                        logger.debug("Naukri: skipping senior role: %s", title[:80])
                        continue
                    url = raw.get("jdURL", "")
                    if not url or url in seen_urls:
                        continue
                    seen_urls.add(url)

                    try:
                        extracted = _parse_job(raw)
                        job, is_new = await _persist_extracted(
                            extracted, html="", link=url, source="naukri", original_ref=url
                        )
                        accepted = await qualify_scraped_job(
                            job,
                            is_new,
                            site="naukri",
                            profile=profile,
                            score_threshold=config.score_threshold,
                            stats=stats,
                        )
                        if accepted:
                            results.append((job, True))
                    except Exception as exc:
                        logger.warning("Failed to persist Naukri job %s: %s", url[:80], exc)

                    if len(results) >= config.results_per_site:
                        return results
    except Exception as exc:
        logger.error("Naukri scrape failed: %s", exc)
        return results

    return results
