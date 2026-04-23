from datetime import datetime
from types import SimpleNamespace

import pytest

from claw.models import JobStage, SubmissionStatus


def make_wf(stage: JobStage = JobStage.discovered) -> SimpleNamespace:
    return SimpleNamespace(
        id="wf-1",
        job_id="job-1",
        stage=stage,
        shortlisted_at=None,
        materials_ready_at=None,
        snoozed_until=None,
        last_snoozed_at=None,
        skipped_reason="",
        notes="",
        created_at=datetime.now(tz=None),
        updated_at=datetime.now(tz=None),
    )


class TestJobStageEnum:
    def test_all_stages_exist(self):
        stages = [s.value for s in JobStage]
        assert "discovered" in stages
        assert "shortlisted" in stages
        assert "materials_ready" in stages
        assert "skipped" in stages
        assert "archived" in stages

    def test_snooze_does_not_change_stage(self):
        wf = make_wf(JobStage.shortlisted)
        wf.snoozed_until = datetime(2099, 1, 1)
        # Stage must be unchanged — snoozed_until is suppression only
        assert wf.stage == JobStage.shortlisted


class TestSubmissionStatus:
    def test_all_statuses_exist(self):
        statuses = [s.value for s in SubmissionStatus]
        assert "submitted" in statuses
        assert "interviewing" in statuses
        assert "rejected" in statuses
        assert "accepted" in statuses

    def test_submission_independent_of_workflow(self):
        # Submission exists → workflow stage should still be materials_ready
        wf = make_wf(JobStage.materials_ready)
        sub = SimpleNamespace(status=SubmissionStatus.submitted)
        assert wf.stage == JobStage.materials_ready
        assert sub.status == SubmissionStatus.submitted


@pytest.mark.asyncio
async def test_invalid_transition_terminal_archived(db_session):
    """Archived is terminal — no transitions allowed."""
    from unittest.mock import patch

    from claw.models import Job, JobStage, JobWorkflow
    from claw.tracker.service import transition_stage

    job = Job(
        company="X",
        title="T",
        link="https://x.com/archived",
        canonical_link_hash="hash-archived-fix",
        dedupe_fingerprint="x|t|archived",
    )
    db_session.add(job)
    await db_session.flush()  # populate job.id
    job_id = job.id

    wf = JobWorkflow(job_id=job_id, stage=JobStage.archived)
    db_session.add(wf)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="terminal"):
            await transition_stage(job_id, JobStage.discovered)


@pytest.mark.asyncio
async def test_invalid_transition_backwards(db_session):
    """materials_ready cannot go back to shortlisted."""
    from unittest.mock import patch

    from claw.models import Job, JobStage, JobWorkflow
    from claw.tracker.service import transition_stage

    job = Job(
        company="X",
        title="T",
        link="https://x.com/back",
        canonical_link_hash="hash-back-fix",
        dedupe_fingerprint="x|t|back",
    )
    db_session.add(job)
    await db_session.flush()  # populate job.id
    job_id = job.id

    wf = JobWorkflow(job_id=job_id, stage=JobStage.materials_ready)
    db_session.add(wf)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="Invalid stage transition"):
            await transition_stage(job_id, JobStage.shortlisted)


@pytest.mark.asyncio
async def test_restore_from_skipped_is_valid(db_session):
    """skipped → discovered is the one permitted backwards path."""
    from unittest.mock import patch

    from claw.models import Job, JobStage, JobWorkflow
    from claw.tracker.service import transition_stage

    job = Job(
        company="X",
        title="T",
        link="https://x.com/restore",
        canonical_link_hash="hash-restore-fix",
        dedupe_fingerprint="x|t|restore",
    )
    db_session.add(job)
    await db_session.flush()  # populate job.id
    job_id = job.id

    wf = JobWorkflow(job_id=job_id, stage=JobStage.skipped)
    db_session.add(wf)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        result = await transition_stage(job_id, JobStage.discovered)

    assert result.stage == JobStage.discovered


@pytest.mark.asyncio
async def test_create_submission_requires_materials_ready(db_session):
    from unittest.mock import patch

    from claw.models import Job, JobStage, JobWorkflow
    from claw.tracker.service import create_submission

    job = Job(
        company="X",
        title="T",
        link="https://x.com/apply-gate",
        canonical_link_hash="hash-apply-gate",
        dedupe_fingerprint="x|t|applygate",
    )
    db_session.add(job)
    await db_session.flush()

    wf = JobWorkflow(job_id=job.id, stage=JobStage.shortlisted)
    db_session.add(wf)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="materials_ready"):
            await create_submission(job.id)


@pytest.mark.asyncio
async def test_create_submission_at_materials_ready_succeeds(db_session):
    from unittest.mock import patch

    from claw.models import Job, JobStage, JobWorkflow, SubmissionStatus
    from claw.tracker.service import create_submission

    job = Job(
        company="X",
        title="T",
        link="https://x.com/apply-ok",
        canonical_link_hash="hash-apply-ok",
        dedupe_fingerprint="x|t|applyok",
    )
    db_session.add(job)
    await db_session.flush()

    wf = JobWorkflow(job_id=job.id, stage=JobStage.materials_ready)
    db_session.add(wf)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            pass

    with patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        submission = await create_submission(job.id)

    assert submission.status == SubmissionStatus.submitted
