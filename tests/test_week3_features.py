"""Tests for Week 3 features: submission lifecycle, YC filter, Gmail, ingest_html, backup."""

import base64
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from claw.models import (
    Job,
    JobStage,
    JobWorkflow,
    Submission,
    SubmissionStatus,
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
        applied_at=datetime.utcnow(),
        follow_up_due=datetime.utcnow() + timedelta(days=6),
        last_action_at=datetime.utcnow(),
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
        applied_at=datetime.utcnow(),
        last_action_at=datetime.utcnow(),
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

    original_due = datetime.utcnow() + timedelta(days=6)
    sub = Submission(
        job_id=job.id,
        status=SubmissionStatus.submitted,
        applied_at=datetime.utcnow(),
        follow_up_due=original_due,
        last_action_at=datetime.utcnow(),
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
        from claw.ingest.yc import _is_intern_relevant

        assert _is_intern_relevant("Software Engineering Intern — Summer 2026")

    def test_entry_level_passes(self):
        from claw.ingest.yc import _is_intern_relevant

        assert _is_intern_relevant("New Grad SWE at Stripe")

    def test_senior_title_blocked(self):
        from claw.ingest.yc import _is_intern_relevant

        assert not _is_intern_relevant("Staff Engineer — Platform")

    def test_director_blocked(self):
        from claw.ingest.yc import _is_intern_relevant

        assert not _is_intern_relevant("Director of Engineering, Growth")

    def test_ambiguous_title_passes(self):
        # No signal → give benefit of the doubt, scoring will filter
        from claw.ingest.yc import _is_intern_relevant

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

    def test_parses_absolute_links(self):
        from claw.ingest.yc import _parse_job_links

        links = _parse_job_links(self._SAMPLE_HTML)
        urls = [u for u, _ in links]
        assert "https://acme.com/jobs/intern" in urls

    def test_parses_relative_hn_links(self):
        from claw.ingest.yc import _parse_job_links

        links = _parse_job_links(self._SAMPLE_HTML)
        urls = [u for u, _ in links]
        assert any("news.ycombinator.com/item?id=12345" in u for u in urls)


# ── Gmail URL extraction ──────────────────────────────────────────────────────


class TestGmailURLExtraction:
    def test_greenhouse_url_extracted(self):
        from claw.ingest.gmail import _extract_job_urls

        body = "Hi! Check this role: https://acme.greenhouse.io/jobs/12345 — apply now"
        urls = _extract_job_urls(body)
        assert any("greenhouse.io" in u for u in urls)

    def test_lever_url_extracted(self):
        from claw.ingest.gmail import _extract_job_urls

        body = "See https://jobs.lever.co/stripe/abc-def for more details."
        urls = _extract_job_urls(body)
        assert any("lever.co" in u for u in urls)

    def test_ashby_url_extracted(self):
        from claw.ingest.gmail import _extract_job_urls

        body = "Apply at https://jobs.ashbyhq.com/openai/engineer-intern"
        urls = _extract_job_urls(body)
        assert any("ashbyhq.com" in u for u in urls)

    def test_trailing_punctuation_stripped(self):
        from claw.ingest.gmail import _extract_job_urls

        body = "See https://acme.greenhouse.io/jobs/99. Come join!"
        urls = _extract_job_urls(body)
        # must not end with a period
        assert all(not u.endswith(".") for u in urls)

    def test_no_urls_returns_empty(self):
        from claw.ingest.gmail import _extract_job_urls

        body = "Hello, we saw your profile on LinkedIn and would love to chat."
        assert _extract_job_urls(body) == []

    def test_deduped_urls(self):
        from claw.ingest.gmail import _extract_job_urls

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
        from claw.ingest.gmail import scrape_gmail_jobs

        service, messages_api = self._service_for_message(
            "ML Internship at Acme",
            "Apply at https://jobs.lever.co/acme/intern-role",
        )

        with (
            patch("claw.ingest.gmail._build_service", return_value=service),
            patch("claw.ingest.url.ingest_url", new=AsyncMock(side_effect=RuntimeError("boom"))),
        ):
            results = await scrape_gmail_jobs()

        assert results == []
        messages_api.modify.assert_not_called()

    @pytest.mark.asyncio
    async def test_senior_email_marked_read_after_skip(self):
        from claw.ingest.gmail import scrape_gmail_jobs

        service, messages_api = self._service_for_message(
            "Senior Backend Engineer",
            "Apply at https://jobs.lever.co/acme/senior-role",
        )

        with (
            patch("claw.ingest.gmail._build_service", return_value=service),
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

        class _FixedLocalDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return datetime(2026, 4, 23, 20, 30)
                return datetime(2026, 4, 24, 2, 0, tzinfo=tz)

        with (
            patch("claw.scheduler.jobs.settings") as mock_settings,
            patch("claw.scheduler.jobs.datetime", _FixedLocalDateTime),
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

        class _FixedLocalDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return datetime(2026, 4, 23, 20, 30)
                return datetime(2026, 4, 24, 2, 0, tzinfo=tz)

        with (
            patch("claw.scheduler.jobs.settings") as mock_settings,
            patch("claw.scheduler.jobs.datetime", _FixedLocalDateTime),
        ):
            mock_settings.database_url = f"sqlite+aiosqlite:///{db_path}"
            mock_settings.backup_dir = str(backup_dir)
            mock_settings.backup_keep_days = 3
            mock_settings.timezone = "Asia/Kolkata"

            from claw.scheduler.jobs import _backup_db

            await _backup_db()

        remaining = sorted(path.name for path in backup_dir.glob("*.db"))
        assert remaining == ["20260404.db", "20260405.db", "20260424.db"]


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
    def test_submitted_shows_waiting_button(self):
        from claw.notify.handlers import _submission_keyboard

        kb = _submission_keyboard("job-1", "submitted")
        assert kb is not None
        all_text = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Waiting" in t for t in all_text)

    def test_submitted_shows_followup1_button(self):
        from claw.notify.handlers import _submission_keyboard

        kb = _submission_keyboard("job-1", "submitted")
        assert kb is not None
        all_text = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Follow-up 1" in t for t in all_text)

    def test_offer_shows_accept_decline(self):
        from claw.notify.handlers import _submission_keyboard

        kb = _submission_keyboard("job-1", "offer")
        assert kb is not None
        all_text = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Accept" in t for t in all_text)
        assert any("Decline" in t for t in all_text)

    def test_terminal_status_returns_none(self):
        from claw.notify.handlers import _submission_keyboard

        assert _submission_keyboard("job-1", "rejected") is None
        assert _submission_keyboard("job-1", "accepted") is None
        assert _submission_keyboard("job-1", "declined") is None


def test_submission_card_uses_status_value():
    from claw.notify.formatting import submission_card

    job = SimpleNamespace(company="Acme", title="Intern", link="https://example.com/job")
    sub = SimpleNamespace(status=SubmissionStatus.submitted, follow_up_due=None)

    card = submission_card(job, sub)
    assert "SubmissionStatus" not in card
    assert "submitted" in card
