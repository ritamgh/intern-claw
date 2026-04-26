"""Tests for Week 3 features: submission lifecycle, YC filter, Gmail, ingest_html, backup."""

import base64
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from claw.models import (
    Job,
    JobStage,
    JobWorkflow,
    Score,
    Submission,
    SubmissionStatus,
    UserProfile,
)
from claw.tracker.service import VALID_SUBMISSION_TRANSITIONS

# ── Submission status machine ─────────────────────────────────────────────────


class TestSubmissionTransitionTable:
    def test_submitted_can_go_to_interviewing(self):
        assert "interviewing" in VALID_SUBMISSION_TRANSITIONS["submitted"]

    def test_submitted_can_go_to_followup1(self):
        assert "followup_1_sent" in VALID_SUBMISSION_TRANSITIONS["submitted"]

    def test_followup1_can_go_to_followup2(self):
        assert "followup_2_sent" in VALID_SUBMISSION_TRANSITIONS["followup_1_sent"]

    def test_interviewing_can_go_to_offer_or_rejected(self):
        allowed = VALID_SUBMISSION_TRANSITIONS["interviewing"]
        assert "offer" in allowed
        assert "rejected" in allowed

    def test_offer_can_go_to_accepted_or_declined(self):
        allowed = VALID_SUBMISSION_TRANSITIONS["offer"]
        assert "accepted" in allowed
        assert "declined" in allowed

    def test_terminal_statuses_have_no_transitions(self):
        for terminal in ("rejected", "accepted", "declined"):
            assert VALID_SUBMISSION_TRANSITIONS[terminal] == set(), f"{terminal} should be terminal"

    def test_cannot_skip_followup1(self):
        # followup_2_sent is NOT directly reachable from submitted
        assert "followup_2_sent" not in VALID_SUBMISSION_TRANSITIONS["submitted"]


@pytest.mark.asyncio
async def test_update_submission_status_valid_transition(db_session):
    from unittest.mock import patch as _patch

    from claw.tracker.service import update_submission_status

    job = Job(
        company="Acme",
        title="Intern",
        link="https://acme.com/j",
        canonical_link_hash="hash-sub-status",
        dedupe_fingerprint="acme|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()

    wf = JobWorkflow(job_id=job.id, stage=JobStage.materials_ready)
    db_session.add(wf)

    sub = Submission(
        job_id=job.id,
        status=SubmissionStatus.submitted,
        applied_at=datetime.now(timezone.utc),
        follow_up_due=datetime.now(timezone.utc) + timedelta(days=6),
        last_action_at=datetime.now(timezone.utc),
    )
    db_session.add(sub)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        result = await update_submission_status(job.id, SubmissionStatus.interviewing)

    assert result.status == SubmissionStatus.interviewing
    # Terminal — follow_up_due should be cleared
    assert result.follow_up_due is None


@pytest.mark.asyncio
async def test_update_submission_status_invalid_transition(db_session):
    from unittest.mock import patch as _patch

    from claw.tracker.service import update_submission_status

    job = Job(
        company="Acme",
        title="Intern2",
        link="https://acme.com/j2",
        canonical_link_hash="hash-sub-bad",
        dedupe_fingerprint="acme|intern2|remote",
    )
    db_session.add(job)
    await db_session.flush()

    wf = JobWorkflow(job_id=job.id, stage=JobStage.materials_ready)
    db_session.add(wf)

    sub = Submission(
        job_id=job.id,
        status=SubmissionStatus.rejected,  # terminal
        applied_at=datetime.now(timezone.utc),
        last_action_at=datetime.now(timezone.utc),
    )
    db_session.add(sub)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="terminal|Invalid status"):
            await update_submission_status(job.id, SubmissionStatus.interviewing)


@pytest.mark.asyncio
async def test_followup_status_advances_due_date(db_session):
    from unittest.mock import patch as _patch

    from claw.tracker.service import update_submission_status

    job = Job(
        company="Bravo",
        title="SWE",
        link="https://bravo.com/j",
        canonical_link_hash="hash-f1-due",
        dedupe_fingerprint="bravo|swe|remote",
    )
    db_session.add(job)
    await db_session.flush()

    wf = JobWorkflow(job_id=job.id, stage=JobStage.materials_ready)
    db_session.add(wf)

    original_due = datetime.now(timezone.utc) + timedelta(days=6)
    sub = Submission(
        job_id=job.id,
        status=SubmissionStatus.submitted,
        applied_at=datetime.now(timezone.utc),
        follow_up_due=original_due,
        last_action_at=datetime.now(timezone.utc),
    )
    db_session.add(sub)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        result = await update_submission_status(job.id, SubmissionStatus.followup_1_sent)

    # follow_up_due should be pushed ~7 days from now
    assert result.follow_up_due is not None
    assert result.follow_up_due > original_due


# ── YC filter ─────────────────────────────────────────────────────────────────


class TestYCFilter:
    def test_intern_title_passes(self):
        from claw.ingest.scrapers.yc import _is_intern_relevant

        assert _is_intern_relevant("Software Engineering Intern — Summer 2026")

    def test_entry_level_passes(self):
        from claw.ingest.scrapers.yc import _is_intern_relevant

        assert _is_intern_relevant("New Grad SWE at Stripe")

    def test_senior_title_blocked(self):
        from claw.ingest.scrapers.yc import _is_intern_relevant

        assert not _is_intern_relevant("Staff Engineer — Platform")

    def test_director_blocked(self):
        from claw.ingest.scrapers.yc import _is_intern_relevant

        assert not _is_intern_relevant("Director of Engineering, Growth")

    def test_ambiguous_title_passes(self):
        # No signal → give benefit of the doubt, scoring will filter
        from claw.ingest.scrapers.yc import _is_intern_relevant

        assert _is_intern_relevant("Software Engineer at Acme (YC W24)")


class TestYCLinkParser:
    _SAMPLE_HTML = """
    <html><body>
    <table><tr><td class="title">
      <a href="https://acme.com/jobs/intern">Software Intern at Acme</a>
    </td></tr>
    <tr><td class="title">
      <a href="item?id=12345">Ask HN: Who's hiring?</a>
    </td></tr>
    </table></body></html>
    """
    _CURRENT_SAMPLE_HTML = """
    <html><body>
    <span class="titleline">
      <a href="https://acme.com/jobs/current-intern">Software Intern at Acme</a>
    </span>
    <span class="titleline">
      <a href="item?id=67890">Launch HN: Hiring interns</a>
    </span>
    </body></html>
    """

    def test_parses_current_titleline_markup(self):
        from claw.ingest.scrapers.yc import _parse_job_links

        links = _parse_job_links(self._CURRENT_SAMPLE_HTML)
        urls = [u for u, _ in links]
        assert "https://acme.com/jobs/current-intern" in urls
        assert any("news.ycombinator.com/item?id=67890" in u for u in urls)

    def test_parses_absolute_links(self):
        from claw.ingest.scrapers.yc import _parse_job_links

        links = _parse_job_links(self._SAMPLE_HTML)
        urls = [u for u, _ in links]
        assert "https://acme.com/jobs/intern" in urls

    def test_parses_relative_hn_links(self):
        from claw.ingest.scrapers.yc import _parse_job_links

        links = _parse_job_links(self._SAMPLE_HTML)
        urls = [u for u, _ in links]
        assert any("news.ycombinator.com/item?id=12345" in u for u in urls)


@pytest.mark.asyncio
async def test_scrape_yc_jobs_skips_existing_urls_before_ingest():
    from claw.ingest.scrapers.qualification import canonical_link_hash
    from claw.ingest.scrapers.yc import scrape_yc_jobs

    html = """
    <span class="titleline"><a href="https://acme.com/jobs/old">Old Intern</a></span>
    <span class="titleline"><a href="https://acme.com/jobs/new">New Intern</a></span>
    """

    class _Response:
        text = html

        def raise_for_status(self):
            return None

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, *a, **kw):
            return _Response()

    fake_job = MagicMock()
    fake_job.id = "job-new"
    stats = MagicMock()

    with (
        patch("claw.ingest.scrapers.yc.httpx.AsyncClient", return_value=_Client()),
        patch(
            "claw.ingest.scrapers.yc.existing_ok_link_hashes",
            new=AsyncMock(return_value={canonical_link_hash("https://acme.com/jobs/old")}),
        ),
        patch("claw.ingest.scrapers.yc.ingest_url", new=AsyncMock(return_value=(fake_job, True))) as mock_ingest,
        patch(
            "claw.ingest.scrapers.yc.qualify_scraped_job",
            new=AsyncMock(return_value=True),
        ),
    ):
        results = await scrape_yc_jobs(batch_size=1, stats=stats)

    mock_ingest.assert_awaited_once_with("https://acme.com/jobs/new", source="yc")
    stats.inc.assert_called_once_with("yc", "duplicates")
    assert results == [(fake_job, True)]


# ── Gmail URL extraction ──────────────────────────────────────────────────────


class TestGmailURLExtraction:
    def test_greenhouse_url_extracted(self):
        from claw.ingest.scrapers.gmail import _extract_job_urls

        body = "Hi! Check this role: https://acme.greenhouse.io/jobs/12345 — apply now"
        urls = _extract_job_urls(body)
        assert any("greenhouse.io" in u for u in urls)

    def test_lever_url_extracted(self):
        from claw.ingest.scrapers.gmail import _extract_job_urls

        body = "See https://jobs.lever.co/stripe/abc-def for more details."
        urls = _extract_job_urls(body)
        assert any("lever.co" in u for u in urls)

    def test_ashby_url_extracted(self):
        from claw.ingest.scrapers.gmail import _extract_job_urls

        body = "Apply at https://jobs.ashbyhq.com/openai/engineer-intern"
        urls = _extract_job_urls(body)
        assert any("ashbyhq.com" in u for u in urls)

    def test_trailing_punctuation_stripped(self):
        from claw.ingest.scrapers.gmail import _extract_job_urls

        body = "See https://acme.greenhouse.io/jobs/99. Come join!"
        urls = _extract_job_urls(body)
        # must not end with a period
        assert all(not u.endswith(".") for u in urls)

    def test_no_urls_returns_empty(self):
        from claw.ingest.scrapers.gmail import _extract_job_urls

        body = "Hello, we saw your profile on LinkedIn and would love to chat."
        assert _extract_job_urls(body) == []

    def test_deduped_urls(self):
        from claw.ingest.scrapers.gmail import _extract_job_urls

        body = (
            "Apply at https://acme.greenhouse.io/jobs/1 or "
            "https://acme.greenhouse.io/jobs/1 (same link twice)"
        )
        urls = _extract_job_urls(body)
        assert len(urls) == 1


class TestGmailMessageHandling:
    @staticmethod
    def _service_for_message(subject: str, body: str):
        service = MagicMock()
        users_api = service.users.return_value
        labels_api = users_api.labels.return_value
        messages_api = users_api.messages.return_value

        labels_api.list.return_value.execute.return_value = {
            "labels": [{"id": "LBL-1", "name": "Recruiters"}]
        }
        messages_api.list.return_value.execute.return_value = {"messages": [{"id": "msg-1"}]}
        encoded_body = base64.urlsafe_b64encode(body.encode("utf-8")).decode("ascii").rstrip("=")
        messages_api.get.return_value.execute.return_value = {
            "payload": {
                "headers": [{"name": "Subject", "value": subject}],
                "body": {"data": encoded_body},
            }
        }
        messages_api.modify.return_value.execute.return_value = {}
        return service, messages_api

    @pytest.mark.asyncio
    async def test_failed_ingest_keeps_message_unread(self):
        from claw.ingest.scrapers.gmail import scrape_gmail_jobs

        service, messages_api = self._service_for_message(
            "ML Internship at Acme",
            "Apply at https://jobs.lever.co/acme/intern-role",
        )

        with (
            patch("claw.ingest.scrapers.gmail._build_service", return_value=service),
            patch("claw.ingest.url.ingest_url", new=AsyncMock(side_effect=RuntimeError("boom"))),
        ):
            results = await scrape_gmail_jobs()

        assert results == []
        messages_api.modify.assert_not_called()

    @pytest.mark.asyncio
    async def test_senior_email_marked_read_after_skip(self):
        from claw.ingest.scrapers.gmail import scrape_gmail_jobs

        service, messages_api = self._service_for_message(
            "Senior Backend Engineer",
            "Apply at https://jobs.lever.co/acme/senior-role",
        )

        with (
            patch("claw.ingest.scrapers.gmail._build_service", return_value=service),
            patch("claw.ingest.url.ingest_url", new=AsyncMock()) as mock_ingest,
        ):
            results = await scrape_gmail_jobs()

        assert results == []
        mock_ingest.assert_not_awaited()
        messages_api.modify.assert_called_once()


# ── SQLite backup ─────────────────────────────────────────────────────────────


class TestDBBackup:
    def _make_db(self, path: str):
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        conn.close()

    @pytest.mark.asyncio
    async def test_backup_creates_file_with_local_date(self, tmp_path):
        db_path = tmp_path / "claw.db"
        self._make_db(str(db_path))
        backup_dir = tmp_path / "backups"
        fixed_utc_now = datetime(2026, 4, 23, 20, 30, tzinfo=timezone.utc)

        with (
            patch("claw.scheduler.jobs.settings") as mock_settings,
            patch("claw.scheduler.jobs.utc_now", return_value=fixed_utc_now),
        ):
            mock_settings.database_url = f"sqlite+aiosqlite:///{db_path}"
            mock_settings.backup_dir = str(backup_dir)
            mock_settings.backup_keep_days = 7
            mock_settings.timezone = "Asia/Kolkata"

            from claw.scheduler.jobs import _backup_db

            await _backup_db()

        assert (backup_dir / "20260424.db").exists()

    @pytest.mark.asyncio
    async def test_prune_old_backups(self, tmp_path):
        db_path = tmp_path / "claw.db"
        self._make_db(str(db_path))
        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        for day in range(1, 6):
            (backup_dir / f"202604{day:02d}.db").touch()
        fixed_utc_now = datetime(2026, 4, 23, 20, 30, tzinfo=timezone.utc)

        with (
            patch("claw.scheduler.jobs.settings") as mock_settings,
            patch("claw.scheduler.jobs.utc_now", return_value=fixed_utc_now),
        ):
            mock_settings.database_url = f"sqlite+aiosqlite:///{db_path}"
            mock_settings.backup_dir = str(backup_dir)
            mock_settings.backup_keep_days = 3
            mock_settings.timezone = "Asia/Kolkata"

            from claw.scheduler.jobs import _backup_db

            await _backup_db()

        remaining = sorted(path.name for path in backup_dir.glob("*.db"))
        assert remaining == ["20260404.db", "20260405.db", "20260424.db"]

    @pytest.mark.asyncio
    async def test_backup_runs_in_executor(self, tmp_path):
        db_path = tmp_path / "claw.db"
        self._make_db(str(db_path))
        backup_dir = tmp_path / "backups"
        fixed_utc_now = datetime(2026, 4, 23, 20, 30, tzinfo=timezone.utc)

        fake_loop = MagicMock()

        async def _run_in_executor(_executor, fn, *args):
            return fn(*args)

        fake_loop.run_in_executor = AsyncMock(side_effect=_run_in_executor)

        with (
            patch("claw.scheduler.jobs.settings") as mock_settings,
            patch("claw.scheduler.jobs.utc_now", return_value=fixed_utc_now),
            patch("claw.scheduler.jobs.asyncio.get_running_loop", return_value=fake_loop),
        ):
            mock_settings.database_url = f"sqlite+aiosqlite:///{db_path}"
            mock_settings.backup_dir = str(backup_dir)
            mock_settings.backup_keep_days = 7
            mock_settings.timezone = "Asia/Kolkata"

            from claw.scheduler.jobs import _backup_db

            await _backup_db()

        fake_loop.run_in_executor.assert_awaited_once()


@pytest.mark.asyncio
async def test_score_and_notify_skips_jobs_with_existing_scores(db_session):
    from sqlalchemy import func, select
    from unittest.mock import patch as _patch

    from claw.scheduler.jobs import _score_and_notify_new_jobs

    job = Job(
        company="Acme",
        title="Intern",
        link="https://acme.com/jobs/1",
        canonical_link_hash="hash-score-skip",
        dedupe_fingerprint="acme|intern|remote",
    )
    profile = UserProfile(
        name="Test",
        year="3rd",
        college="IIT",
        preferred_roles=["Intern"],
        preferred_locations=["Remote"],
        excluded_roles=[],
        skill_keywords=["Python"],
        startup_themes=[],
        resume_path="resume/test.yaml",
    )
    db_session.add_all([job, profile])
    await db_session.flush()
    db_session.add(
        Score(
            job_id=job.id,
            skill_match=10,
            preference=10,
            internship_suitability=10,
            ease_of_application=5,
            freshness=5,
            referral_potential=0,
            total=40,
            reasoning="cached",
        )
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            return False

    fake_app = MagicMock()
    fake_app.bot.send_message = AsyncMock()

    with _patch("claw.scheduler.jobs.get_session", side_effect=lambda: _FakeGS()), _patch(
        "claw.scoring.rules.score_job", new=AsyncMock()
    ) as mock_score_job:
        await _score_and_notify_new_jobs([job], fake_app, "🤖 Test:")

    mock_score_job.assert_not_awaited()
    score_count = await db_session.scalar(select(func.count(Score.id)))
    assert score_count == 1
    fake_app.bot.send_message.assert_awaited_once()


# ── ingest_html de-dup ────────────────────────────────────────────────────────


class TestIngestHtmlDedup:
    def test_dedupe_fingerprint_stable(self):
        from claw.ingest.url import _dedupe_fingerprint

        fp1 = _dedupe_fingerprint("Acme Corp", "SWE Intern", "Bangalore, India")
        fp2 = _dedupe_fingerprint("Acme Corp", "SWE Intern", "Bangalore, India")
        assert fp1 == fp2

    def test_dedupe_fingerprint_case_insensitive(self):
        from claw.ingest.url import _dedupe_fingerprint

        fp1 = _dedupe_fingerprint("Acme", "swe intern", "bangalore")
        fp2 = _dedupe_fingerprint("ACME", "SWE Intern", "Bangalore")
        assert fp1 == fp2

    def test_dedupe_fingerprint_strips_punctuation(self):
        from claw.ingest.url import _dedupe_fingerprint

        fp1 = _dedupe_fingerprint("Acme, Inc.", "SWE-Intern", "Bangalore!")
        fp2 = _dedupe_fingerprint("Acme Inc", "SWEIntern", "Bangalore")
        assert fp1 == fp2


# ── Submission keyboard ───────────────────────────────────────────────────────


class TestSubmissionKeyboard:
    @pytest.mark.asyncio
    async def test_submitted_shows_waiting_button(self):
        from claw.notify.handlers import _submission_keyboard

        with patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-followup")),
        ):
            kb = await _submission_keyboard("job-1", "submitted")
        assert kb is not None
        all_text = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Waiting" in t for t in all_text)

    @pytest.mark.asyncio
    async def test_submitted_shows_followup1_button(self):
        from claw.notify.handlers import _submission_keyboard

        with patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-followup")),
        ):
            kb = await _submission_keyboard("job-1", "submitted")
        assert kb is not None
        all_text = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Follow-up 1" in t for t in all_text)
        assert any("Draft Follow-up" in t for t in all_text)

    @pytest.mark.asyncio
    async def test_offer_shows_accept_decline(self):
        from claw.notify.handlers import _submission_keyboard

        with patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-thankyou")),
        ):
            kb = await _submission_keyboard("job-1", "offer")
        assert kb is not None
        all_text = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Accept" in t for t in all_text)
        assert any("Decline" in t for t in all_text)
        assert any("Draft Thank-you" in t for t in all_text)

    @pytest.mark.asyncio
    async def test_terminal_status_returns_none(self):
        from claw.notify.handlers import _submission_keyboard

        assert await _submission_keyboard("job-1", "rejected") is None
        assert await _submission_keyboard("job-1", "accepted") is None
        assert await _submission_keyboard("job-1", "declined") is None


def test_submission_card_uses_status_value():
    from claw.notify.formatting import submission_card

    job = SimpleNamespace(company="Acme", title="Intern", link="https://example.com/job")
    sub = SimpleNamespace(status=SubmissionStatus.submitted, follow_up_due=None, notes="")

    card = submission_card(job, sub)
    assert "SubmissionStatus" not in card
    assert "submitted" in card
