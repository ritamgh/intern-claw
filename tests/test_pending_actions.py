from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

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
    assert action.expires_at > datetime.now(timezone.utc)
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
    remaining = await db_session.scalar(select(func.count()).select_from(PendingAction))
    assert remaining == 0


@pytest.mark.asyncio
async def test_resolve_expired_action(db_session):
    from claw.tracker.service import resolve_pending_action

    expired_action = PendingAction(
        action_type=ActionType.reseed_profile,
        payload={},
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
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
    remaining = await db_session.scalar(select(func.count()).select_from(PendingAction))
    assert remaining == 0


@pytest.mark.asyncio
async def test_create_pending_action_prunes_stale_rows(db_session):
    from claw.tracker.service import create_pending_action

    db_session.add_all(
        [
            PendingAction(
                action_type=ActionType.skip_job,
                payload={},
                expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
            ),
            PendingAction(
                action_type=ActionType.skip_job,
                payload={},
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                resolved_at=datetime.now(timezone.utc),
                outcome="confirmed",
            ),
        ]
    )
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", return_value=_FakeGS()):
        action = await create_pending_action(ActionType.mark_applied, {"job_id": "abc"})

    remaining_ids = (
        await db_session.scalars(select(PendingAction.id).order_by(PendingAction.created_at))
    ).all()
    assert remaining_ids == [action.id]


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
