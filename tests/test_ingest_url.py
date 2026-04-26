import pytest

from claw.ingest.url import _dedupe_fingerprint, _link_hash, canonicalize_url


class TestCanonicalizeUrl:
    def test_strips_utm_params(self):
        url = "https://example.com/job?utm_source=linkedin&utm_campaign=x&id=123"
        canon = canonicalize_url(url)
        assert "utm_source" not in canon
        assert "id=123" in canon

    def test_strips_ref(self):
        url = "https://example.com/job?ref=twitter&position=dev"
        canon = canonicalize_url(url)
        assert "ref=" not in canon
        assert "position=dev" in canon

    def test_lowercases_scheme_and_host(self):
        url = "HTTPS://Example.COM/Job"
        canon = canonicalize_url(url)
        assert canon.startswith("https://example.com")

    def test_drops_fragment(self):
        url = "https://example.com/job#section"
        canon = canonicalize_url(url)
        assert "#" not in canon

    def test_strips_trailing_slash(self):
        url1 = canonicalize_url("https://example.com/job/")
        url2 = canonicalize_url("https://example.com/job")
        assert url1 == url2

    def test_strips_linkedin_tracking_params_and_www(self):
        url = "https://www.linkedin.com/jobs/view/123/?currentJobId=123&trackingId=x&trk=public_jobs"
        canon = canonicalize_url(url)
        assert canon == "https://linkedin.com/jobs/view/123"


class TestLinkHash:
    def test_same_url_same_hash(self):
        url = "https://example.com/job?id=1"
        assert _link_hash(url) == _link_hash(url)

    def test_different_urls_different_hashes(self):
        assert _link_hash("https://a.com") != _link_hash("https://b.com")


class TestDedupeFingerprint:
    def test_normalizes_company_title_location(self):
        fp = _dedupe_fingerprint("Acme Corp", "Software Engineer Intern", "Bangalore, India")
        assert "|" in fp
        assert " " not in fp

    def test_case_insensitive(self):
        fp1 = _dedupe_fingerprint("Acme", "SWE Intern", "Bangalore")
        fp2 = _dedupe_fingerprint("ACME", "swe intern", "BANGALORE")
        assert fp1 == fp2

    def test_strips_special_chars(self):
        fp1 = _dedupe_fingerprint("Acme Corp.", "SWE-Intern", "Bangalore")
        fp2 = _dedupe_fingerprint("Acme Corp", "SWE Intern", "Bangalore")
        assert fp1 == fp2

    def test_normalizes_common_location_noise(self):
        fp1 = _dedupe_fingerprint("Acme", "SWE Intern", "Bengaluru, Karnataka, India")
        fp2 = _dedupe_fingerprint("Acme", "SWE Intern", "Bangalore")
        assert fp1 == fp2

    def test_normalizes_remote_location_noise(self):
        fp1 = _dedupe_fingerprint("Acme", "SWE Intern", "Remote - India")
        fp2 = _dedupe_fingerprint("Acme", "SWE Intern", "Remote")
        assert fp1 == fp2


import hashlib
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from claw.ingest.url import ingest_html
from claw.models import Job, JobWorkflow, ParseStatus
from claw.schemas import JobExtract


@pytest.mark.asyncio
async def test_retry_after_error_row(db_session):
    """Error rows should be deleted during hard-dedup, allowing retries."""
    from sqlalchemy import func, select

    url = "https://example.com/retry-job"
    canonical = url
    link_hash = hashlib.sha256(canonical.encode()).hexdigest()

    # Seed an error row for the same hash
    error_job = Job(
        company="unknown",
        title="unknown",
        link=canonical,
        canonical_link_hash=link_hash,
        dedupe_fingerprint="unknown|unknown|unknown",
        raw_html="",
        parse_status=ParseStatus.error,
        source_metadata={},
    )
    db_session.add(error_job)
    await db_session.flush()  # Flush to get the ID
    error_job_id = error_job.id
    assert error_job_id is not None

    # Now create the workflow with the valid job_id
    wf = JobWorkflow(job_id=error_job_id)
    db_session.add(wf)
    await db_session.flush()

    # Verify initial state
    count_before = await db_session.scalar(select(func.count(Job.id)))
    assert count_before == 1

    # Simulate the hard-dedup check with deletion
    from sqlalchemy import delete as sql_delete

    existing = await db_session.scalar(select(Job).where(Job.canonical_link_hash == link_hash))
    assert existing is not None
    assert existing.parse_status == ParseStatus.error

    # This is what ingest_url does: delete the error row
    await db_session.execute(sql_delete(JobWorkflow).where(JobWorkflow.job_id == existing.id))
    await db_session.execute(sql_delete(Job).where(Job.id == existing.id))
    await db_session.flush()

    # Verify deletion worked
    count_after_delete = await db_session.scalar(select(func.count(Job.id)))
    assert count_after_delete == 0, "Error job should be deleted"

    # Now insert a new job with the same hash - should succeed
    new_job = Job(
        company="Acme",
        title="Intern",
        description="Build things.",
        location="Remote",
        internship_flag=True,
        extracted_skills=["Python"],
        link=canonical,
        canonical_link_hash=link_hash,
        dedupe_fingerprint="acme|intern|remote",
        raw_html="<html>job</html>",
        parse_status=ParseStatus.ok,
        source_metadata={},
    )
    db_session.add(new_job)
    await db_session.flush()

    # Verify new job has a valid ID and is different from error job
    assert new_job.id is not None
    assert new_job.id != error_job_id
    assert new_job.company == "Acme"
    assert new_job.parse_status == ParseStatus.ok


@pytest.mark.asyncio
async def test_ingest_html_retries_after_error_row(db_session):
    """ingest_html should delete a prior error row and recreate the job cleanly."""
    from sqlalchemy import select

    canonical = canonicalize_url("https://example.com/jobs/from-paste")
    link_hash = _link_hash(canonical)

    error_job = Job(
        company="unknown",
        title="unknown",
        link=canonical,
        canonical_link_hash=link_hash,
        dedupe_fingerprint="unknown|unknown|unknown",
        raw_html="",
        parse_status=ParseStatus.error,
        source_metadata={"original_ref": canonical, "error": "timeout"},
    )
    db_session.add(error_job)
    await db_session.flush()
    db_session.add(JobWorkflow(job_id=error_job.id))
    await db_session.flush()

    extracted = JobExtract(
        company="Acme",
        title="Platform Intern",
        description="Build systems.",
        location="Remote",
        internship_flag=True,
        extracted_skills=["Python"],
        link=canonical,
    )

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    with (
        patch("claw.ingest.url.get_session", side_effect=lambda: _FakeGS()),
        patch("claw.ingest.url.complete", new=AsyncMock(return_value=extracted)),
    ):
        job, is_new = await ingest_html("<html><body>Platform intern role at Acme.</body></html>")

    assert is_new is True
    rows = (
        (await db_session.execute(select(Job).where(Job.canonical_link_hash == link_hash)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].id == job.id
    assert rows[0].parse_status == ParseStatus.ok
    assert rows[0].company == "Acme"


@pytest.mark.asyncio
async def test_persist_extracted_returns_existing_for_exact_canonical_link(db_session):
    from sqlalchemy import func, select

    from claw.ingest.url import _persist_extracted

    canonical = canonicalize_url("https://example.com/jobs/exact")
    existing = Job(
        company="Acme",
        title="Platform Intern",
        description="Build systems.",
        location="Remote",
        internship_flag=True,
        extracted_skills=["Python"],
        link=canonical,
        canonical_link_hash=_link_hash(canonical),
        dedupe_fingerprint=_dedupe_fingerprint("Acme", "Platform Intern", "Remote"),
        raw_html="<html>existing</html>",
        parse_status=ParseStatus.ok,
        source="linkedin",
        source_metadata={"original_ref": canonical},
    )
    db_session.add(existing)
    await db_session.flush()
    db_session.add(JobWorkflow(job_id=existing.id))
    await db_session.flush()

    extracted = JobExtract(
        company="Acme",
        title="Platform Intern",
        description="Build systems.",
        location="Remote",
        internship_flag=True,
        extracted_skills=["Python"],
        posted_date="2026-04-24",
    )
    raw_link = "https://example.com/jobs/exact/?utm_source=linkedin"

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    with patch("claw.ingest.url.get_session", side_effect=lambda: _FakeGS()):
        job, is_new = await _persist_extracted(
            extracted,
            html="<html>fresh</html>",
            link=raw_link,
            source="linkedin",
            original_ref=raw_link,
        )

    count = await db_session.scalar(
        select(func.count(Job.id)).where(Job.canonical_link_hash == _link_hash(canonical))
    )
    assert job.id == existing.id
    assert is_new is False
    assert count == 1


@pytest.mark.asyncio
async def test_reconcile_soft_duplicate_keeps_single_winner(db_engine):
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from claw.ingest.url import _reconcile_soft_duplicate

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _fake_get_session():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async with factory() as session:
        winner = Job(
            company="Acme",
            title="Intern",
            description="Build things.",
            location="Remote",
            internship_flag=True,
            extracted_skills=["Python"],
            link="https://example.com/jobs/1",
            canonical_link_hash="hash-race-1",
            dedupe_fingerprint="acme|intern|remote",
            raw_html="<html>1</html>",
            parse_status=ParseStatus.ok,
            source_metadata={"original_ref": "https://example.com/jobs/1"},
        )
        loser = Job(
            company="Acme",
            title="Intern",
            description="Build things.",
            location="Remote",
            internship_flag=True,
            extracted_skills=["Python"],
            link="https://example.com/jobs/2",
            canonical_link_hash="hash-race-2",
            dedupe_fingerprint="acme|intern|remote",
            raw_html="<html>2</html>",
            parse_status=ParseStatus.ok,
            source_metadata={"original_ref": "https://example.com/jobs/2"},
        )
        session.add_all([winner, loser])
        await session.flush()
        session.add_all([JobWorkflow(job_id=winner.id), JobWorkflow(job_id=loser.id)])
        await session.flush()
        winner_id = winner.id
        loser_id = loser.id
        await session.commit()

    with patch("claw.ingest.url.get_session", side_effect=lambda: _fake_get_session()):
        resolved, is_new = await _reconcile_soft_duplicate(loser_id, "acme|intern|remote")

    async with factory() as session:
        count = await session.scalar(
            select(func.count(Job.id)).where(Job.dedupe_fingerprint == "acme|intern|remote")
        )
        kept = await session.get(Job, winner_id)
        removed = await session.get(Job, loser_id)

    assert resolved.id == winner_id
    assert is_new is False
    assert count == 1
    assert kept is not None
    assert removed is None
