import logging
import re

import httpx

from claw.ingest.url import ingest_url
from claw.models import Job
from claw.tracing import traceable

from .qualification import (
    ScraperStats,
    canonical_link_hash,
    existing_ok_link_hashes,
    qualify_scraped_job,
)

logger = logging.getLogger(__name__)

_YC_JOBS_URL = "https://news.ycombinator.com/jobs"

_INTERN_SIGNALS = {
    "intern",
    "internship",
    "entry level",
    "entry-level",
    "new grad",
    "fresh grad",
    "junior",
    "0-1 year",
    "0-2 year",
    "early career",
}
_SENIOR_SIGNALS = {
    "senior",
    "staff",
    "principal",
    "lead engineer",
    "engineering manager",
    "director",
    "head of",
    "vp ",
    "vp,",
    "vice president",
}


def _is_intern_relevant(text: str) -> bool:
    t = text.lower()
    if any(s in t for s in _SENIOR_SIGNALS):
        return False
    # Explicit intern signal → definitely include
    if any(s in t for s in _INTERN_SIGNALS):
        return True
    # No strong signal either way → give benefit of the doubt (scoring will filter)
    return True


def _parse_job_links(html: str) -> list[tuple[str, str]]:
    """Extract (url, title_text) pairs from HN jobs page HTML."""
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        results: list[tuple[str, str]] = []
        for a in soup.select("span.titleline > a[href], td.title > a[href]"):
            href = str(a.get("href", ""))
            text = a.get_text(strip=True)
            if href.startswith("http"):
                results.append((href, text))
            elif href.startswith("item?id="):
                results.append((f"https://news.ycombinator.com/{href}", text))
        return results
    except ImportError:
        logger.warning("beautifulsoup4 not installed, falling back to regex parser")
        return _parse_job_links_regex(html)


def _parse_job_links_regex(html: str) -> list[tuple[str, str]]:
    pattern = re.compile(r'href="(https?://[^"]+)"[^>]*>([^<]{10,120})</a>')
    return [(m.group(1), m.group(2)) for m in pattern.finditer(html)]


@traceable(
    run_type="tool",
    name="scrapers.yc",
    process_inputs=lambda inputs: {
        "batch_size": inputs.get("batch_size"),
        "score_threshold": inputs.get("score_threshold"),
    },
    process_outputs=lambda output: {"accepted": len(output)},
)
async def scrape_yc_jobs(
    batch_size: int = 20,
    *,
    profile: object | None = None,
    score_threshold: float = 40.0,
    stats: ScraperStats | None = None,
) -> list[tuple[Job, bool]]:
    """
    Scrape YC/HN jobs page and ingest relevant job postings.
    Returns list of (job, is_new) tuples.
    """
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
            resp = await client.get(
                _YC_JOBS_URL,
                headers={"User-Agent": "Mozilla/5.0 (compatible; InternClaw/1.0)"},
            )
            resp.raise_for_status()
    except Exception as exc:
        logger.error("Failed to fetch YC jobs page: %s", exc)
        return []

    links_with_text = _parse_job_links(resp.text)
    filtered = [(url, text) for url, text in links_with_text if _is_intern_relevant(text)]
    existing_hashes = await existing_ok_link_hashes([url for url, _text in filtered])

    logger.info(
        "YC scrape: %d total links, %d after filter (batch_size=%d)",
        len(links_with_text),
        len(filtered),
        batch_size,
    )

    results: list[tuple[Job, bool]] = []
    for url, _text in filtered:
        if len(results) >= batch_size:
            break
        if canonical_link_hash(url) in existing_hashes:
            logger.info("YC duplicate skipped before ingest for url=%s", url)
            if stats is not None:
                stats.inc("yc", "duplicates")
            continue
        try:
            job, is_new = await ingest_url(url, source="yc")
            if is_new:
                logger.info("YC new job: %s — %s", job.company, job.title)
            accepted = await qualify_scraped_job(
                job,
                is_new,
                site="yc",
                profile=profile,
                score_threshold=score_threshold,
                stats=stats,
            )
            if accepted:
                results.append((job, True))
        except Exception as exc:
            logger.warning("Failed to ingest YC job %s: %s", url[:80], exc)

    return results
