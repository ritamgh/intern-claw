from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from claw.ingest.url import _dedupe_fingerprint, _link_hash, canonicalize_url
from claw.models import (
    ActionType,
    Job,
    JobStage,
    JobWorkflow,
    Submission,
    SubmissionStatus,
    UserProfile,
)
from claw.notify.formatting import submission_card
from claw.schemas import parse_submission_notes
from claw.time_utils import utc_now


class _FakeGS:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *args):
        return False


def _make_update(user_id=12345):
    user = MagicMock(id=user_id)
    message = MagicMock()
    message.reply_text = AsyncMock(return_value=MagicMock(edit_text=AsyncMock()))
    update = MagicMock(effective_user=user, message=message)
    update.message.reply_text = message.reply_text
    return update


def _make_context(args=None):
    ctx = MagicMock()
    ctx.args = args or []
    return ctx


def _make_callback_update(data="pending-id", user_id=12345):
    user = MagicMock(id=user_id)
    query = MagicMock()
    query.data = data
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.message = MagicMock(reply_text=AsyncMock())
    update = MagicMock(effective_user=user, callback_query=query)
    return update


@pytest.mark.asyncio
async def test_dispatch_callback_send_outreach_followup_sets_flag(db_session):
    from claw.notify.callbacks import dispatch_callback

    job = Job(
        company="Acme",
        title="Backend Intern",
        link="https://example.com/jobs/1",
        canonical_link_hash="hash-outreach-1",
        dedupe_fingerprint="acme|backendintern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(JobWorkflow(job_id=job.id, stage=JobStage.materials_ready))
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.waiting_reply,
            applied_at=utc_now() - timedelta(days=4, hours=1),
            follow_up_due=utc_now() + timedelta(days=2),
            last_action_at=utc_now(),
            outreach_sent=False,
        )
    )
    db_session.add(
        UserProfile(
            name="Ritam",
            year="3",
            college="Test College",
            resume_path="resume/master_resume.yaml",
        )
    )
    await db_session.flush()

    pending_action = SimpleNamespace(
        action_type=ActionType.send_outreach,
        payload={"job_id": job.id, "kind": "followup", "callback_action": "draft_outreach"},
    )
    update = _make_callback_update()

    with (
        patch("claw.notify.callbacks.settings") as mock_settings,
        patch(
            "claw.notify.callbacks.resolve_pending_action",
            new=AsyncMock(return_value=pending_action),
        ),
        patch("claw.notify.callbacks.get_session", side_effect=lambda: _FakeGS(db_session)),
        patch(
            "claw.notify.callbacks.load_resume",
            return_value=SimpleNamespace(name="Ritam", summary="", skills=[], experience=[]),
        ),
        patch(
            "claw.notify.callbacks.generate_outreach",
            new=AsyncMock(return_value="Just following up on my application."),
        ) as mock_generate,
        patch("claw.notify.callbacks.log_event", new=AsyncMock()),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await dispatch_callback(update, _make_context())

    update.callback_query.answer.assert_awaited_once()
    update.callback_query.message.reply_text.assert_awaited_once()
    assert "Follow\\-up Draft" in update.callback_query.message.reply_text.await_args.args[0]
    assert mock_generate.await_args.args[0] == "followup"
    assert mock_generate.await_args.kwargs["days_since"] == 4

    sub = await db_session.scalar(select(Submission).where(Submission.job_id == job.id))
    assert sub is not None
    assert sub.outreach_sent is True


@pytest.mark.asyncio
async def test_job_command_exact_id_returns_single_card(db_session):
    from claw.notify.handlers import job_command

    job = Job(
        company="ExactCo",
        title="ML Intern",
        link="https://example.com/jobs/exact",
        canonical_link_hash="hash-job-exact",
        dedupe_fingerprint="exactco|mlintern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(JobWorkflow(job_id=job.id, stage=JobStage.discovered))
    await db_session.flush()

    update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS(db_session)),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-archive")),
        ),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await job_command(update, _make_context([job.id]))

    update.message.reply_text.assert_awaited_once()
    sent_text = update.message.reply_text.await_args.args[0]
    assert "ExactCo" in sent_text
    assert "ML Intern" in sent_text


@pytest.mark.asyncio
async def test_job_command_fuzzy_returns_ranked_matches_and_threshold(db_session):
    from claw.notify.handlers import job_command

    job_one = Job(
        company="Acme Labs",
        title="Platform Intern",
        link="https://example.com/jobs/a",
        canonical_link_hash="hash-job-fuzzy-a",
        dedupe_fingerprint="acmelabs|platformintern|remote",
    )
    job_two = Job(
        company="ByteWorks",
        title="Data Engineering Intern",
        link="https://example.com/jobs/b",
        canonical_link_hash="hash-job-fuzzy-b",
        dedupe_fingerprint="byteworks|dataengineeringintern|remote",
    )
    db_session.add_all([job_one, job_two])
    await db_session.flush()
    db_session.add_all(
        [
            JobWorkflow(job_id=job_one.id, stage=JobStage.discovered),
            JobWorkflow(job_id=job_two.id, stage=JobStage.shortlisted),
        ]
    )
    await db_session.flush()

    update = _make_update()
    weak_update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS(db_session)),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await job_command(update, _make_context(["Acmee", "Platform", "Internn"]))
        await job_command(weak_update, _make_context(["zzzzq"]))

    fuzzy_text = update.message.reply_text.await_args.args[0]
    assert "Matches for" in fuzzy_text
    assert "score" in fuzzy_text
    assert "Acme Labs" in fuzzy_text

    weak_text = weak_update.message.reply_text.await_args.args[0]
    assert "No jobs found" in weak_text


@pytest.mark.asyncio
async def test_snoozed_command_lists_only_active_and_unsnooze_clears_fields(db_session):
    from claw.notify.handlers import snoozed_command, unsnooze_command

    active = Job(
        company="FutureCo",
        title="Intern",
        link="https://example.com/jobs/future",
        canonical_link_hash="hash-snooze-future",
        dedupe_fingerprint="futureco|intern|remote",
    )
    expired = Job(
        company="PastCo",
        title="Intern",
        link="https://example.com/jobs/past",
        canonical_link_hash="hash-snooze-past",
        dedupe_fingerprint="pastco|intern|remote",
    )
    db_session.add_all([active, expired])
    await db_session.flush()
    db_session.add_all(
        [
            JobWorkflow(
                job_id=active.id,
                stage=JobStage.shortlisted,
                snoozed_until=utc_now() + timedelta(days=2),
                last_snoozed_at=utc_now(),
            ),
            JobWorkflow(
                job_id=expired.id,
                stage=JobStage.shortlisted,
                snoozed_until=utc_now() - timedelta(days=1),
                last_snoozed_at=utc_now() - timedelta(days=3),
            ),
        ]
    )
    await db_session.flush()

    update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS(db_session)),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-unsnooze")),
        ),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await snoozed_command(update, _make_context())

    update.message.reply_text.assert_awaited_once()
    snoozed_text = update.message.reply_text.await_args.args[0]
    assert "FutureCo" in snoozed_text
    assert "PastCo" not in snoozed_text

    unsnooze_update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS(db_session)),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await unsnooze_command(unsnooze_update, _make_context([active.id]))

    workflow = await db_session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == active.id))
    assert workflow is not None
    assert workflow.snoozed_until is None
    assert workflow.last_snoozed_at is None


@pytest.mark.asyncio
async def test_update_job_field_recomputes_hashes_and_rejects_conflicts(db_session):
    from claw.tracker.service import update_job_field

    job_one = Job(
        company="Acme",
        title="SWE Intern",
        location="Remote",
        link="https://example.com/jobs/original",
        canonical_link_hash=_link_hash(canonicalize_url("https://example.com/jobs/original")),
        dedupe_fingerprint=_dedupe_fingerprint("Acme", "SWE Intern", "Remote"),
    )
    job_two = Job(
        company="Beta",
        title="ML Intern",
        location="Bangalore",
        link="https://example.com/jobs/conflict",
        canonical_link_hash=_link_hash(canonicalize_url("https://example.com/jobs/conflict")),
        dedupe_fingerprint=_dedupe_fingerprint("Beta", "ML Intern", "Bangalore"),
    )
    db_session.add_all([job_one, job_two])
    await db_session.flush()

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS(db_session)):
        await update_job_field(job_one.id, "link", "https://example.com/jobs/new?utm_source=test")
        await update_job_field(job_one.id, "company", "Gamma")

        updated = await db_session.get(Job, job_one.id)
        assert updated is not None
        assert updated.link == "https://example.com/jobs/new"
        assert updated.canonical_link_hash == _link_hash("https://example.com/jobs/new")
        assert updated.dedupe_fingerprint == _dedupe_fingerprint("Gamma", "SWE Intern", "Remote")

        with pytest.raises(ValueError, match="already belongs"):
            await update_job_field(job_one.id, "link", job_two.link)

        with pytest.raises(ValueError, match="duplicate"):
            await update_job_field(job_one.id, "company", "Beta")
            await update_job_field(job_one.id, "title", "ML Intern")
            await update_job_field(job_one.id, "location", "Bangalore")


@pytest.mark.asyncio
async def test_edit_command_rejects_disallowed_field(db_session):
    from claw.notify.handlers import edit_command

    job = Job(
        company="Acme",
        title="Intern",
        link="https://example.com/jobs/edit",
        canonical_link_hash="hash-edit-disallowed",
        dedupe_fingerprint="acme|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()

    update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS(db_session)),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await edit_command(update, _make_context([job.id, "id=new-id"]))

    sent_text = update.message.reply_text.await_args.args[0]
    assert "not editable" in sent_text


@pytest.mark.asyncio
async def test_note_command_appends_json_and_submission_card_shows_latest_notes(db_session):
    from claw.notify.handlers import note_command
    from claw.tracker.service import append_submission_note

    job = Job(
        company="NotesCo",
        title="Intern",
        link="https://example.com/jobs/note",
        canonical_link_hash="hash-note-command",
        dedupe_fingerprint="notesco|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(JobWorkflow(job_id=job.id, stage=JobStage.materials_ready))
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.submitted,
            applied_at=utc_now(),
            last_action_at=utc_now(),
        )
    )
    await db_session.flush()

    update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS(db_session)),
        patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS(db_session)),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-note")),
        ),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await note_command(update, _make_context([job.id, "Recruiter", "asked", "for", "availability"]))
        await append_submission_note(job.id, "Phone screen scheduled")
        await append_submission_note(job.id, "Sent thank-you email")
        await append_submission_note(job.id, "Waiting for panel round")

    sub = await db_session.scalar(select(Submission).where(Submission.job_id == job.id))
    assert sub is not None
    notes = parse_submission_notes(sub.notes)
    assert len(notes) == 4
    assert notes[0].text == "Recruiter asked for availability"

    update.message.reply_text.assert_any_await("✅ Note added.")
    rendered = submission_card(job, sub)
    assert "Waiting for panel round" in rendered
    assert "Sent thank\\-you email" in rendered
    assert "Phone screen scheduled" in rendered
    assert "Recruiter asked for availability" not in rendered


@pytest.mark.asyncio
async def test_archive_pending_action_moves_job_and_archived_list_shows_it(db_session):
    from claw.notify.callbacks import _dispatch_pending
    from claw.notify.handlers import _send_list_results, top_command

    job = Job(
        company="ArchiveCo",
        title="Intern",
        link="https://example.com/jobs/archive",
        canonical_link_hash="hash-archive-job",
        dedupe_fingerprint="archiveco|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(JobWorkflow(job_id=job.id, stage=JobStage.discovered))
    await db_session.flush()

    pending_action = SimpleNamespace(
        action_type=ActionType.archive_job,
        payload={"job_id": job.id, "callback_action": "archive"},
    )
    query = MagicMock(edit_message_text=AsyncMock())

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS(db_session)):
        await _dispatch_pending(query, pending_action)

    workflow = await db_session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job.id))
    assert workflow is not None
    assert workflow.stage == JobStage.archived
    query.edit_message_text.assert_awaited_once()

    reply_text = AsyncMock()
    with patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS(db_session)):
        await _send_list_results(reply_text, "archived")

    archived_text = reply_text.await_args.args[0]
    assert "ArchiveCo" in archived_text

    update = _make_update()
    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS(db_session)),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await top_command(update, _make_context())

    assert "No shortlisted jobs yet" in update.message.reply_text.await_args.args[0]
