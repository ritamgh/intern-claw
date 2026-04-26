from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest


def _make_update(user_id=12345):
    user = MagicMock(id=user_id)
    msg = MagicMock()
    msg.reply_text = AsyncMock(return_value=MagicMock(edit_text=AsyncMock()))
    update = MagicMock(effective_user=user, message=msg)
    update.message.reply_text = msg.reply_text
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
    update = MagicMock(effective_user=user, callback_query=query)
    return update


@pytest.mark.asyncio
async def test_pack_command_missing_arg():
    from claw.notify.handlers import pack_command

    update = _make_update()
    context = _make_context(args=[])
    with patch("claw.notify.handlers.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 12345
        await pack_command(update, context)
    update.message.reply_text.assert_called_once()
    call_args = update.message.reply_text.call_args[0][0]
    assert "Usage" in call_args


@pytest.mark.asyncio
async def test_pack_command_no_profile():
    from claw.notify.handlers import pack_command

    update = _make_update()
    context = _make_context(args=["abc123"])
    sent_msg = MagicMock(edit_text=AsyncMock())
    update.message.reply_text = AsyncMock(return_value=sent_msg)

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.scalar = AsyncMock(return_value=None)
    mock_session.get = AsyncMock(return_value=None)

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await pack_command(update, context)

    sent_msg.edit_text.assert_called_once()
    assert (
        "profile" in sent_msg.edit_text.call_args[0][0].lower()
        or "No profile" in sent_msg.edit_text.call_args[0][0]
    )


@pytest.mark.asyncio
async def test_apply_command_missing_arg():
    from claw.notify.handlers import apply_command

    update = _make_update()
    context = _make_context(args=[])
    with patch("claw.notify.handlers.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 12345
        await apply_command(update, context)
    update.message.reply_text.assert_called_once()
    assert "Usage" in update.message.reply_text.call_args[0][0]


@pytest.mark.asyncio
async def test_top_command_rejects_non_integer_arg():
    from claw.notify.handlers import top_command

    update = _make_update()
    context = _make_context(args=["abc"])

    with patch("claw.notify.handlers.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 12345
        await top_command(update, context)

    update.message.reply_text.assert_awaited_once()
    assert "integer" in update.message.reply_text.await_args.args[0]


@pytest.mark.asyncio
async def test_apply_command_job_not_found():
    from claw.notify.handlers import apply_command

    update = _make_update()
    context = _make_context(args=["nonexistent-id"])

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.get = AsyncMock(return_value=None)

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await apply_command(update, context)

    update.message.reply_text.assert_called_once()
    assert "not found" in update.message.reply_text.call_args[0][0].lower()


@pytest.mark.asyncio
async def test_followups_command_no_results():
    from claw.notify.handlers import followups_command

    update = _make_update()
    context = _make_context()

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_result = MagicMock()
    mock_result.all = MagicMock(return_value=[])
    mock_session.execute = AsyncMock(return_value=mock_result)

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await followups_command(update, context)

    update.message.reply_text.assert_called_once()
    call_text = update.message.reply_text.call_args[0][0]
    assert "caught up" in call_text.lower() or "no follow" in call_text.lower()


@pytest.mark.asyncio
async def test_followups_command_includes_waiting_reply(db_session):
    from claw.models import Job, Submission, SubmissionStatus
    from claw.notify.handlers import followups_command

    update = _make_update()
    context = _make_context()

    job = Job(
        company="Acme",
        title="Intern",
        link="https://example.com/jobs/1",
        canonical_link_hash="hash-followup-waiting",
        dedupe_fingerprint="acme|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.waiting_reply,
            applied_at=datetime.now(timezone.utc) - timedelta(days=7),
            follow_up_due=datetime.now(timezone.utc) - timedelta(days=1),
            last_action_at=datetime.now(timezone.utc) - timedelta(days=2),
        )
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-followup")),
        ),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await followups_command(update, context)

    update.message.reply_text.assert_awaited_once()
    sent_text = update.message.reply_text.await_args.args[0]
    assert "Acme" in sent_text
    assert "waiting\\_reply" in sent_text


@pytest.mark.asyncio
async def test_followups_command_skips_snoozed_due_jobs(db_session):
    from claw.models import Job, JobWorkflow, JobStage, Submission, SubmissionStatus
    from claw.notify.handlers import followups_command
    from claw.time_utils import utc_now

    update = _make_update()
    context = _make_context()

    job = Job(
        company="SnoozedCo",
        title="Intern",
        link="https://example.com/jobs/snoozed",
        canonical_link_hash="hash-followup-snoozed",
        dedupe_fingerprint="snoozedco|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        JobWorkflow(
            job_id=job.id,
            stage=JobStage.materials_ready,
            snoozed_until=utc_now() + timedelta(days=2),
        )
    )
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.waiting_reply,
            applied_at=datetime.now(timezone.utc) - timedelta(days=7),
            follow_up_due=datetime.now(timezone.utc) - timedelta(days=1),
            last_action_at=datetime.now(timezone.utc) - timedelta(days=2),
        )
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await followups_command(update, context)

    update.message.reply_text.assert_awaited_once()
    assert "caught up" in update.message.reply_text.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_digest_command_counts_followup1_due_items(db_session):
    from claw.models import Job, Submission, SubmissionStatus
    from claw.notify.handlers import digest_command

    update = _make_update()
    context = _make_context()

    job = Job(
        company="Bravo",
        title="ML Intern",
        link="https://example.com/jobs/2",
        canonical_link_hash="hash-followup-f1",
        dedupe_fingerprint="bravo|mlintern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.followup_1_sent,
            applied_at=datetime.now(timezone.utc) - timedelta(days=14),
            follow_up_due=datetime.now(timezone.utc) - timedelta(hours=3),
            last_action_at=datetime.now(timezone.utc) - timedelta(days=7),
        )
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await digest_command(update, context)

    update.message.reply_text.assert_awaited_once()
    sent_text = update.message.reply_text.await_args.args[0]
    assert "1 follow\\-up due today" in sent_text


@pytest.mark.asyncio
async def test_digest_command_ignores_snoozed_followup_items(db_session):
    from claw.models import Job, JobWorkflow, JobStage, Submission, SubmissionStatus
    from claw.notify.handlers import digest_command
    from claw.time_utils import utc_now

    update = _make_update()
    context = _make_context()

    job = Job(
        company="MutedCo",
        title="ML Intern",
        link="https://example.com/jobs/muted",
        canonical_link_hash="hash-followup-muted",
        dedupe_fingerprint="mutedco|mlintern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        JobWorkflow(
            job_id=job.id,
            stage=JobStage.materials_ready,
            snoozed_until=utc_now() + timedelta(days=3),
        )
    )
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.followup_1_sent,
            applied_at=datetime.now(timezone.utc) - timedelta(days=14),
            follow_up_due=datetime.now(timezone.utc) - timedelta(hours=3),
            last_action_at=datetime.now(timezone.utc) - timedelta(days=7),
        )
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await digest_command(update, context)

    update.message.reply_text.assert_awaited_once()
    sent_text = update.message.reply_text.await_args.args[0]
    assert "follow\\-up due today" not in sent_text


@pytest.mark.asyncio
async def test_send_followup_reminders_skips_snoozed_jobs(db_session):
    from claw.models import Job, JobWorkflow, JobStage, Submission, SubmissionStatus
    from claw.scheduler.jobs import _send_followup_reminders
    from claw.time_utils import utc_now

    job = Job(
        company="SchedulerMute",
        title="Intern",
        link="https://example.com/jobs/scheduler-muted",
        canonical_link_hash="hash-scheduler-muted",
        dedupe_fingerprint="schedulermute|intern|remote",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        JobWorkflow(
            job_id=job.id,
            stage=JobStage.materials_ready,
            snoozed_until=utc_now() + timedelta(days=1),
        )
    )
    db_session.add(
        Submission(
            job_id=job.id,
            status=SubmissionStatus.waiting_reply,
            applied_at=datetime.now(timezone.utc) - timedelta(days=5),
            follow_up_due=datetime.now(timezone.utc) - timedelta(hours=2),
            last_action_at=datetime.now(timezone.utc) - timedelta(days=1),
        )
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    app = MagicMock()
    app.bot.send_message = AsyncMock()

    with (
        patch("claw.scheduler.jobs.settings") as mock_settings,
        patch("claw.scheduler.jobs.get_session", side_effect=lambda: _FakeGS()),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await _send_followup_reminders(app)

    app.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_command_shows_filter_buttons():
    from claw.notify.handlers import list_command

    update = _make_update()
    context = _make_context()

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_result = MagicMock()
    mock_result.all = MagicMock(return_value=[])
    mock_session.execute = AsyncMock(return_value=mock_result)

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await list_command(update, context)

    assert update.message.reply_text.await_count == 1
    first_call = update.message.reply_text.await_args_list[0]
    assert first_call.args[0] == "Choose a list filter."
    first_markup = first_call.kwargs["reply_markup"]
    callback_ids = [button.callback_data for row in first_markup.inline_keyboard for button in row]
    assert "list_filter:discovered" in callback_ids
    assert "list_filter:submitted" in callback_ids
    assert "list_filter:not_scored" not in callback_ids
    assert all(not button.text.startswith("• ") for row in first_markup.inline_keyboard for button in row)


@pytest.mark.asyncio
async def test_list_command_with_filter_sends_results_then_bottom_selector():
    from claw.notify.handlers import list_command

    update = _make_update()
    context = _make_context(args=["submitted"])

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers._send_list_results", new=AsyncMock()) as mock_send,
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await list_command(update, context)

    mock_send.assert_awaited_once_with(update.message.reply_text, "submitted")
    assert update.message.reply_text.await_count == 1
    selector_call = update.message.reply_text.await_args_list[0]
    assert selector_call.args[0] == "Choose another list filter. Current: Submitted"
    callback_ids = [
        button.callback_data
        for row in selector_call.kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert "list_filter:submitted" in callback_ids


@pytest.mark.asyncio
async def test_list_command_accepts_not_scored_filter_without_button():
    from claw.notify.handlers import list_command

    update = _make_update()
    context = _make_context(args=["not_scored"])

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers._send_list_results", new=AsyncMock()) as mock_send,
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await list_command(update, context)

    mock_send.assert_awaited_once()
    assert mock_send.await_args.args[1] == "not_scored"
    markup = update.message.reply_text.await_args.kwargs["reply_markup"]
    callback_ids = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert "list_filter:not_scored" not in callback_ids


@pytest.mark.asyncio
async def test_send_list_results_materials_ready_shows_saved_pack():
    from claw.notify.handlers import _send_list_results

    reply_text = AsyncMock()
    job = SimpleNamespace(
        id="job-1",
        company="Acme",
        title="ML Intern",
        location="Remote",
        link="https://example.com/job-1",
    )
    score = SimpleNamespace(
        total=82.0,
        skill_match=30.0,
        preference=18.0,
        internship_suitability=20.0,
        ease_of_application=6.0,
        freshness=5.0,
        referral_potential=3.0,
        reasoning="Strong fit",
    )
    workflow = SimpleNamespace(
        stage="materials_ready",
        snoozed_until=None,
        notes='{"summary":"Great match for LLM work.","bullets":["Built X","Shipped Y"],"outreach":"Hi team"}',
    )

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_result = MagicMock()
    mock_result.all = MagicMock(return_value=[(job, score, workflow)])
    mock_session.execute = AsyncMock(return_value=mock_result)

    with (
        patch("claw.notify.handlers.get_session", return_value=mock_session),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-archive")),
        ),
    ):
        await _send_list_results(reply_text, "materials_ready")

    reply_text.assert_awaited_once()
    text = reply_text.await_args.args[0]
    assert "Acme" in text
    assert "ML Intern" in text
    assert "82" in text


@pytest.mark.asyncio
async def test_send_list_results_releases_session_before_pending_buttons():
    from claw.notify.handlers import _send_list_results

    reply_text = AsyncMock()
    session_closed = False
    job = SimpleNamespace(
        id="job-1",
        company="Acme",
        title="ML Intern",
        location="Remote",
        link="https://example.com/job-1",
    )
    score = SimpleNamespace(
        total=82.0,
        skill_match=30.0,
        preference=18.0,
        internship_suitability=20.0,
        ease_of_application=6.0,
        freshness=5.0,
        referral_potential=3.0,
        reasoning="Strong fit",
    )
    workflow = SimpleNamespace(
        stage="materials_ready",
        snoozed_until=None,
        notes="",
    )

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.all = MagicMock(return_value=[(job, score, workflow)])
    mock_session.execute = AsyncMock(return_value=mock_result)

    class _FakeGS:
        async def __aenter__(self):
            return mock_session

        async def __aexit__(self, *args):
            nonlocal session_closed
            session_closed = True

    async def fake_create_pending_action(*args, **kwargs):
        assert session_closed
        return SimpleNamespace(id="pending-action")

    with (
        patch("claw.notify.handlers.get_session", return_value=_FakeGS()),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(side_effect=fake_create_pending_action),
        ),
    ):
        await _send_list_results(reply_text, "materials_ready")

    reply_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_list_results_submitted_uses_job_action_keyboard():
    from claw.notify.handlers import _send_list_results

    reply_text = AsyncMock()
    job = SimpleNamespace(
        id="job-1",
        company="Crossing Hurdles",
        title="ML Engineer",
        location="Remote",
        link="https://example.com/job-1",
    )
    submission = SimpleNamespace(
        status="submitted",
        follow_up_due=datetime(2026, 4, 29, tzinfo=timezone.utc),
        notes="",
    )
    workflow = SimpleNamespace(snoozed_until=None)

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_result = MagicMock()
    mock_result.all = MagicMock(return_value=[(job, submission, workflow)])
    mock_session.execute = AsyncMock(return_value=mock_result)

    with (
        patch("claw.notify.handlers.get_session", return_value=mock_session),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-followup")),
        ),
    ):
        await _send_list_results(reply_text, "submitted")

    reply_text.assert_awaited_once()
    call = reply_text.await_args
    assert call.kwargs["parse_mode"] == "MarkdownV2"
    keyboard = call.kwargs["reply_markup"]
    callback_ids = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert f"sub_status:{job.id}:waiting_reply" in callback_ids
    assert f"sub_status:{job.id}:followup_1_sent" in callback_ids
    assert f"sub_status:{job.id}:interviewing" in callback_ids
    assert f"sub_status:{job.id}:rejected" in callback_ids
    assert "pending-followup" in callback_ids


def test_build_scheduler_returns_scheduler():
    from unittest.mock import MagicMock

    from claw.scheduler.jobs import build_scheduler

    app = MagicMock()
    scheduler = build_scheduler(app)
    assert scheduler is not None
    job_ids = [job.id for job in scheduler.get_jobs()]
    assert "daily_digest" in job_ids
    assert "followup_scan" in job_ids
    assert "yc_ingest_0930" not in job_ids
    assert "yc_ingest_1400" not in job_ids
    assert "yc_ingest_2000" not in job_ids
    assert "platform_ingest_0945" in job_ids
    assert "platform_ingest_1430" in job_ids
    assert "platform_ingest_2030" in job_ids
    if scheduler.running:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_job_keyboard_shows_expected_discovered_actions():
    from claw.models import JobStage
    from claw.notify.handlers import _job_keyboard

    with patch(
        "claw.notify.handlers.create_pending_action",
        new=AsyncMock(
            side_effect=[
                SimpleNamespace(id="pending-shortlist"),
                SimpleNamespace(id="pending-skip"),
                SimpleNamespace(id="pending-archive"),
                SimpleNamespace(id="pending-snooze"),
            ]
        ),
    ):
        keyboard = await _job_keyboard("job-abc", stage=JobStage.discovered)

    callback_ids = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert callback_ids == [
        "pending-shortlist",
        "pending-skip",
        "pending-archive",
        "pending-snooze",
    ]


@pytest.mark.asyncio
async def test_dispatch_callback_expired_pending_id():
    from claw.notify.callbacks import dispatch_callback

    update = _make_callback_update(data="pending-123")
    context = _make_context()

    with (
        patch("claw.notify.callbacks.settings") as mock_settings,
        patch("claw.notify.callbacks.resolve_pending_action", new=AsyncMock(return_value=None)),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        mock_settings.follow_up_days = 6
        await dispatch_callback(update, context)

    update.callback_query.answer.assert_called_once()
    update.callback_query.edit_message_text.assert_called_once()
    assert "expired" in update.callback_query.edit_message_text.call_args[0][0].lower()


@pytest.mark.asyncio
async def test_dispatch_callback_list_filter():
    from claw.notify.callbacks import dispatch_callback

    update = _make_callback_update(data="list_filter:submitted")
    update.callback_query.message = MagicMock(reply_text=AsyncMock())
    context = _make_context()

    with (
        patch("claw.notify.callbacks.settings") as mock_settings,
        patch("claw.notify.callbacks._send_list_results", new=AsyncMock()) as mock_send,
    ):
        mock_settings.telegram_allowed_user_id = 12345
        mock_settings.follow_up_days = 6
        await dispatch_callback(update, context)

    update.callback_query.answer.assert_called_once()
    update.callback_query.edit_message_text.assert_called_once()
    assert update.callback_query.edit_message_text.call_args.args[0] == "Selected: Submitted"
    mock_send.assert_awaited_once()
    update.callback_query.message.reply_text.assert_awaited_once()
    assert update.callback_query.message.reply_text.call_args.args[0] == (
        "Choose another list filter. Current: Submitted"
    )


@pytest.mark.asyncio
async def test_dispatch_callback_ignores_stale_query_answer():
    from claw.notify.callbacks import dispatch_callback

    update = _make_callback_update(data="list_filter:submitted")
    update.callback_query.answer = AsyncMock(
        side_effect=BadRequest("Query is too old and response timeout expired or query id is invalid")
    )
    update.callback_query.message = MagicMock(reply_text=AsyncMock())
    context = _make_context()

    with (
        patch("claw.notify.callbacks.settings") as mock_settings,
        patch("claw.notify.callbacks._send_list_results", new=AsyncMock()) as mock_send,
    ):
        mock_settings.telegram_allowed_user_id = 12345
        mock_settings.follow_up_days = 6
        await dispatch_callback(update, context)

    update.callback_query.answer.assert_awaited_once()
    update.callback_query.edit_message_text.assert_awaited_once()
    mock_send.assert_awaited_once()
    update.callback_query.message.reply_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_apply_command_blocked_wrong_stage():
    """apply_command must reject jobs not at materials_ready stage."""
    from types import SimpleNamespace

    from claw.models import JobStage
    from claw.notify.handlers import apply_command

    update = _make_update()
    context = _make_context(args=["job-123"])

    mock_job = SimpleNamespace(id="job-123", company="Acme", title="Intern")
    mock_wf = SimpleNamespace(stage=JobStage.discovered)

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.get = AsyncMock(return_value=mock_job)
    mock_session.scalar = AsyncMock(side_effect=[mock_wf, None])

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await apply_command(update, context)

    update.message.reply_text.assert_called_once()
    msg = update.message.reply_text.call_args[0][0]
    assert "materials_ready" in msg


@pytest.mark.asyncio
async def test_pack_command_blocked_on_discovered_job():
    """pack_command must reject a discovered job (shortlist first)."""
    from types import SimpleNamespace

    from claw.models import JobStage
    from claw.notify.handlers import pack_command

    update = _make_update()
    context = _make_context(args=["job-456"])
    sent_msg = MagicMock(edit_text=AsyncMock())
    update.message.reply_text = AsyncMock(return_value=sent_msg)

    mock_profile = SimpleNamespace(
        resume_path="resume/master_resume.yaml",
        skill_keywords=["Python"],
        preferred_roles=[],
        preferred_locations=[],
        startup_themes=[],
    )
    mock_job = SimpleNamespace(
        id="job-456",
        company="Acme",
        title="Intern",
        description="Build things.",
        location="Remote",
        extracted_skills=["Python"],
    )

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_wf = SimpleNamespace(stage=JobStage.discovered)
    mock_session.scalar = AsyncMock(side_effect=[mock_profile, mock_wf])
    mock_session.get = AsyncMock(return_value=mock_job)

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await pack_command(update, context)

    sent_msg.edit_text.assert_called_once()
    last_call = sent_msg.edit_text.call_args[0][0]
    assert "Shortlist" in last_call or "shortlisted" in last_call


@pytest.mark.asyncio
async def test_apply_command_confirm_button_uses_pending_id():
    from claw.models import JobStage
    from claw.notify.handlers import apply_command

    update = _make_update()
    context = _make_context(args=["job-789"])

    mock_job = SimpleNamespace(id="job-789", company="Acme", title="Intern")
    mock_wf = SimpleNamespace(stage=JobStage.materials_ready)

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.get = AsyncMock(return_value=mock_job)
    mock_session.scalar = AsyncMock(side_effect=[mock_wf, None])

    with (
        patch("claw.notify.handlers.settings") as mock_settings,
        patch("claw.notify.handlers.get_session", return_value=mock_session),
        patch(
            "claw.notify.handlers.create_pending_action",
            new=AsyncMock(return_value=SimpleNamespace(id="pending-confirm")),
        ),
    ):
        mock_settings.telegram_allowed_user_id = 12345
        await apply_command(update, context)

    reply_markup = update.message.reply_text.call_args.kwargs["reply_markup"]
    confirm_button = reply_markup.inline_keyboard[0][0]
    cancel_button = reply_markup.inline_keyboard[0][1]
    assert confirm_button.callback_data == "pending-confirm"
    assert cancel_button.callback_data == "cancel:pending-confirm"
