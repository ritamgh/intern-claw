from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from claw.models import ActionType, PendingAction


@pytest.mark.asyncio
async def test_create_pending_action(db_session):
    from claw.tracker.service import create_pending_action

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", return_value=_FakeGS()):
        action = await create_pending_action(ActionType.mark_applied, {"job_id": "abc"})

    assert action.action_type == ActionType.mark_applied
    assert action.payload["job_id"] == "abc"
    assert action.expires_at > datetime.utcnow()
    assert action.resolved_at is None


@pytest.mark.asyncio
async def test_resolve_pending_action(db_session):
    from claw.tracker.service import create_pending_action, resolve_pending_action

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", return_value=_FakeGS()):
        action = await create_pending_action(ActionType.snooze_job, {"job_id": "xyz"})
        resolved = await resolve_pending_action(action.id, outcome="confirmed")

    assert resolved is not None
    assert resolved.outcome == "confirmed"
    assert resolved.resolved_at is not None


@pytest.mark.asyncio
async def test_resolve_expired_action(db_session):
    from claw.tracker.service import resolve_pending_action

    expired_action = PendingAction(
        action_type=ActionType.reseed_profile,
        payload={},
        expires_at=datetime.utcnow() - timedelta(hours=1),
    )
    db_session.add(expired_action)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", return_value=_FakeGS()):
        result = await resolve_pending_action(expired_action.id, outcome="confirmed")

    assert result is None


@pytest.mark.asyncio
async def test_resolve_missing_action(db_session):
    from claw.tracker.service import resolve_pending_action

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", return_value=_FakeGS()):
        result = await resolve_pending_action("nonexistent-uuid-1234", outcome="confirmed")

    assert result is None
