import hashlib
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx
import trafilatura
from sqlalchemy import delete, select

from claw.db import get_session, retry_on_lock
from claw.llm import complete
from claw.models import Job, JobWorkflow, ParseStatus
from claw.schemas import JobExtract

logger = logging.getLogger(__name__)

# URL params that carry no canonical meaning (tracking, referral, etc.)
_STRIP_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_content",
    "utm_term",
    "ref",
    "referer",
    "source",
    "via",
    "share",
    "fbclid",
    "gclid",
}

# Freshness window for soft de-dup (days)
_DEDUP_WINDOW_DAYS = 60

_EXTRACT_SYSTEM_PROMPT = "Extract job details from the text. Return JSON only."


def canonicalize_url(url: str) -> str:
    """Strip tracking params and normalize URL."""
    parsed = urlparse(url.strip())
    params = {k: v for k, v in parse_qs(parsed.query).items() if k not in _STRIP_PARAMS}
    clean_query = urlencode({k: v[0] for k, v in params.items()}, quote_via=lambda s, *_: s)
    canonical = urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/") or "/",
            parsed.params,
            clean_query,
            "",  # drop fragment
        )
    )
    return canonical


def _link_hash(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def _dedupe_fingerprint(company: str, title: str, location: str) -> str:
    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())

    return f"{norm(company)}|{norm(title)}|{norm(location)}"


async def _fetch_html(url: str) -> str:
    async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
        response = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
        response.raise_for_status()
        return response.text


def _extract_text(html: str, url: str) -> str:
    text = trafilatura.extract(html, include_links=False, include_images=False)
    if text:
        return text
    # Fallback: readability-lxml
    try:
        from readability import Document

        doc = Document(html)
        return doc.summary()
    except Exception:
        return html[:5000]


async def _clear_error_row_for_retry(session, existing: Job, *, link: str) -> None:
    logger.info(
        "hard_dedup hit error row for url=%s job_id=%s — deleting for retry",
        link,
        existing.id,
    )
    await session.execute(delete(JobWorkflow).where(JobWorkflow.job_id == existing.id))
    await session.execute(delete(Job).where(Job.id == existing.id))
    await session.flush()


async def _persist_extracted(
    extracted: JobExtract,
    *,
    html: str,
    link: str,
    source: str,
    original_ref: str,
) -> tuple[Job, bool]:
    """Apply soft de-dup and persist a pre-extracted job. Returns (job, is_new)."""
    link_hash = _link_hash(link)
    fingerprint = _dedupe_fingerprint(extracted.company, extracted.title, extracted.location)

    posted_date: datetime | None = None
    if extracted.posted_date:
        try:
            posted_date = datetime.fromisoformat(extracted.posted_date)
        except ValueError:
            pass

    async with get_session() as session:
        cutoff = datetime.utcnow() - timedelta(days=_DEDUP_WINDOW_DAYS)
        existing_soft = await session.scalar(
            select(Job).where(
                Job.dedupe_fingerprint == fingerprint,
                Job.parse_status == ParseStatus.ok,
                (Job.posted_date.is_(None)) | (Job.posted_date >= cutoff),
            )
        )
        if existing_soft is not None:
            logger.info("soft_dedup hit fingerprint=%s, appending source_metadata", fingerprint)
            meta = dict(existing_soft.source_metadata)
            alt = meta.setdefault("alternate_urls", [])
            if link not in alt:
                alt.append(link)
            existing_soft.source_metadata = meta
            return existing_soft, False

        job = Job(
            company=extracted.company,
            title=extracted.title,
            description=extracted.description,
            location=extracted.location,
            internship_flag=extracted.internship_flag,
            extracted_skills=extracted.extracted_skills,
            link=link,
            canonical_link_hash=link_hash,
            dedupe_fingerprint=fingerprint,
            posted_date=posted_date,
            raw_html=html[:100_000],
            parse_status=ParseStatus.ok,
            source=source,
            source_metadata={"original_ref": original_ref},
        )
        session.add(job)
        await session.flush()
        wf = JobWorkflow(job_id=job.id)
        session.add(wf)

    logger.info(
        "ingested job_id=%s company=%s title=%s source=%s",
        job.id,
        job.company,
        job.title,
        source,
    )
    return job, True


@retry_on_lock(attempts=3, backoff_ms=50)
async def ingest_url(url: str, source: str = "manual_url") -> tuple[Job, bool]:
    """
    Fetch, parse, de-dup, and persist a job URL.

    Returns (job, is_new) where is_new=False means an existing row was returned.
    Raises httpx.HTTPError on fetch failure (stored in parse_status=error).
    """
    canonical = canonicalize_url(url)
    link_hash = _link_hash(canonical)

    async with get_session() as session:
        # Hard de-dup: exact canonical URL match
        existing = await session.scalar(select(Job).where(Job.canonical_link_hash == link_hash))
        if existing is not None:
            if existing.parse_status == ParseStatus.error:
                await _clear_error_row_for_retry(session, existing, link=canonical)
            else:
                logger.info("hard_dedup hit for url=%s job_id=%s", canonical, existing.id)
                return existing, False

    # Fetch HTML outside session block
    try:
        html = await _fetch_html(canonical)
    except Exception as exc:
        logger.error("fetch_error url=%s: %s", canonical, exc)
        async with get_session() as session:
            job = Job(
                company="unknown",
                title="unknown",
                link=canonical,
                canonical_link_hash=link_hash,
                dedupe_fingerprint="unknown|unknown|unknown",
                raw_html="",
                parse_status=ParseStatus.error,
                source=source,
                source_metadata={"original_ref": url, "error": str(exc)},
            )
            session.add(job)
            await session.flush()
            wf = JobWorkflow(job_id=job.id)
            session.add(wf)
        raise

    text = _extract_text(html, canonical)

    # LLM extraction outside session block
    extracted: JobExtract = await complete(
        "extract",
        messages=[
            {"role": "system", "content": _EXTRACT_SYSTEM_PROMPT},
            {"role": "user", "content": text[:8000]},
        ],
        schema=JobExtract,
    )

    return await _persist_extracted(
        extracted, html=html, link=canonical, source=source, original_ref=url
    )


@retry_on_lock(attempts=3, backoff_ms=50)
async def ingest_html(content: str, source: str = "manual_html") -> tuple[Job, bool]:
    """
    Ingest a job from raw HTML or plain text (bypasses URL fetch).
    Useful for pasting job descriptions directly.
    """
    text = _extract_text(content, "pasted-content")
    if not text:
        text = content

    extracted: JobExtract = await complete(
        "extract",
        messages=[
            {"role": "system", "content": _EXTRACT_SYSTEM_PROMPT},
            {"role": "user", "content": text[:8000]},
        ],
        schema=JobExtract,
    )

    # Use extracted link if present; otherwise synthetic placeholder
    if extracted.link and extracted.link.startswith("http"):
        canonical = canonicalize_url(extracted.link)
        link_hash = _link_hash(canonical)
        async with get_session() as session:
            existing = await session.scalar(select(Job).where(Job.canonical_link_hash == link_hash))
            if existing is not None:
                if existing.parse_status == ParseStatus.error:
                    await _clear_error_row_for_retry(session, existing, link=canonical)
                else:
                    return existing, False
    else:
        fp = _dedupe_fingerprint(extracted.company, extracted.title, extracted.location)
        canonical = f"https://pasted-html/{fp[:16]}"

    return await _persist_extracted(
        extracted, html=content, link=canonical, source=source, original_ref="pasted_content"
    )
