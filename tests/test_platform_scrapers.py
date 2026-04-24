"""Tests for platform scrapers: config, ScraperConfig, jobspy adapter, naukri, scheduler job."""

import pytest

# ── Config ────────────────────────────────────────────────────────────────────


def test_platform_ingest_enabled_defaults_true():
    from claw.config import settings

    assert settings.platform_ingest_enabled is True


def test_platform_score_notify_threshold_defaults_40():
    from claw.config import settings

    assert settings.platform_score_notify_threshold == 40.0


# ── UserProfile.scraper_config ────────────────────────────────────────────────


def test_user_profile_has_scraper_config_field():
    from claw.models import UserProfile

    assert hasattr(UserProfile, "scraper_config")


@pytest.mark.asyncio
async def test_scraper_config_nullable(db_session):
    from claw.models import UserProfile

    profile = UserProfile(
        name="Test",
        year="3rd",
        college="IIT",
        preferred_roles=[],
        preferred_locations=[],
        excluded_roles=[],
        skill_keywords=[],
        startup_themes=[],
        resume_path="resume/test.yaml",
    )
    db_session.add(profile)
    await db_session.flush()
    assert profile.scraper_config is None


# ── ScraperConfig ─────────────────────────────────────────────────────────────


def test_scraper_config_defaults():
    from claw.ingest.scrapers.base import ScraperConfig

    cfg = ScraperConfig(query="ML intern", location="India")
    assert cfg.results_per_site == 20
    assert cfg.score_threshold == 40.0
    assert cfg.linkedin_enabled is True
    assert cfg.indeed_enabled is True
    assert cfg.glassdoor_enabled is True
    assert cfg.naukri_enabled is True


def test_scraper_config_to_dict_round_trips():
    from claw.ingest.scrapers.base import ScraperConfig

    cfg = ScraperConfig(query="data intern", location="Bangalore", results_per_site=10)
    d = cfg.to_dict()
    restored = ScraperConfig.from_dict(d)
    assert restored.query == "data intern"
    assert restored.results_per_site == 10


def test_scraper_config_from_profile_uses_skills_and_location():
    from types import SimpleNamespace

    from claw.ingest.scrapers.base import ScraperConfig

    profile = SimpleNamespace(
        skill_keywords=["Python", "ML"],
        preferred_roles=["SWE intern"],
        preferred_locations=["Bangalore"],
    )
    cfg = ScraperConfig.from_profile(profile)
    assert cfg.location == "Bangalore"
    assert len(cfg.query) > 0


def test_scraper_config_from_profile_fallback_location():
    from types import SimpleNamespace

    from claw.ingest.scrapers.base import ScraperConfig

    profile = SimpleNamespace(skill_keywords=[], preferred_roles=[], preferred_locations=[])
    cfg = ScraperConfig.from_profile(profile)
    assert cfg.location == "India"
    assert cfg.query == "software intern"


# ── JobSpy adapter ────────────────────────────────────────────────────────────


def _make_jobspy_row(**overrides):
    """Build a fake pandas-style dict for jobspy output."""
    from datetime import date

    row = {
        "site": "linkedin",
        "title": "ML Intern",
        "company": "DeepMind",
        "location": "Bangalore, India",
        "job_url": "https://linkedin.com/jobs/view/123",
        "description": "Join our ML team. Skills: Python, PyTorch.",
        "date_posted": date(2026, 4, 20),
        "job_type": ["internship"],
        "is_remote": False,
    }
    row.update(overrides)
    return row


def test_map_jobspy_row_to_job_extract():
    from claw.ingest.scrapers.jobspy_adapter import _map_row_to_job_extract

    row = _make_jobspy_row()
    extract = _map_row_to_job_extract(row)
    assert extract.title == "ML Intern"
    assert extract.company == "DeepMind"
    assert extract.location == "Bangalore, India"
    assert extract.link == "https://linkedin.com/jobs/view/123"
    assert extract.internship_flag is True
    assert extract.posted_date == "2026-04-20"
    assert extract.extracted_skills == []


def test_map_jobspy_row_non_internship():
    from claw.ingest.scrapers.jobspy_adapter import _map_row_to_job_extract

    row = _make_jobspy_row(job_type=["full-time"], title="Software Engineer")
    extract = _map_row_to_job_extract(row)
    assert extract.internship_flag is False


def test_map_jobspy_row_none_values():
    from claw.ingest.scrapers.jobspy_adapter import _map_row_to_job_extract

    row = _make_jobspy_row(description=None, date_posted=None, job_type=None)
    extract = _map_row_to_job_extract(row)
    assert extract.description == ""
    assert extract.posted_date is None
    assert extract.internship_flag is False


@pytest.mark.asyncio
async def test_scrape_jobspy_calls_persist_for_new_jobs():
    from unittest.mock import AsyncMock, MagicMock, patch

    from claw.ingest.scrapers.base import ScraperConfig
    from claw.ingest.scrapers.jobspy_adapter import scrape_jobspy

    fake_row = _make_jobspy_row()
    fake_df = MagicMock()
    fake_df.iterrows.return_value = iter([(0, fake_row)])

    fake_job = MagicMock()
    fake_job.id = "job-1"

    config = ScraperConfig(
        query="ML intern",
        location="India",
        linkedin_enabled=True,
        indeed_enabled=False,
        glassdoor_enabled=False,
    )

    with (
        patch("jobspy.scrape_jobs", return_value=fake_df) as mock_scrape,
        patch(
            "claw.ingest.scrapers.jobspy_adapter._persist_extracted",
            new_callable=AsyncMock,
            return_value=(fake_job, True),
        ) as mock_persist,
    ):
        results = await scrape_jobspy(config)

    mock_scrape.assert_called_once()
    mock_persist.assert_called_once()
    assert results == {"linkedin": [(fake_job, True)]}


@pytest.mark.asyncio
async def test_scrape_jobspy_offloads_blocking_call_to_executor():
    from unittest.mock import AsyncMock, MagicMock, patch

    from claw.ingest.scrapers.base import ScraperConfig
    from claw.ingest.scrapers.jobspy_adapter import scrape_jobspy

    fake_row = _make_jobspy_row()
    fake_df = MagicMock()
    fake_df.iterrows.return_value = iter([(0, fake_row)])

    fake_job = MagicMock()
    fake_job.id = "job-1"

    fake_loop = MagicMock()

    async def _run_in_executor(_executor, fn):
        return fn()

    fake_loop.run_in_executor = AsyncMock(side_effect=_run_in_executor)

    config = ScraperConfig(
        query="ML intern",
        location="India",
        linkedin_enabled=True,
        indeed_enabled=False,
        glassdoor_enabled=False,
    )

    with (
        patch("claw.ingest.scrapers.jobspy_adapter.asyncio.get_running_loop", return_value=fake_loop),
        patch("jobspy.scrape_jobs", return_value=fake_df) as mock_scrape,
        patch(
            "claw.ingest.scrapers.jobspy_adapter._persist_extracted",
            new_callable=AsyncMock,
            return_value=(fake_job, True),
        ) as mock_persist,
    ):
        results = await scrape_jobspy(config)

    fake_loop.run_in_executor.assert_awaited_once()
    mock_scrape.assert_called_once()
    mock_persist.assert_called_once()
    assert results == {"linkedin": [(fake_job, True)]}


# ── Naukri scraper ────────────────────────────────────────────────────────────

_NAUKRI_FAKE_RESPONSE = {
    "noOfJobs": 2,
    "jobDetails": [
        {
            "jobTitle": "ML Intern",
            "companyName": "Google India",
            "jdURL": "https://www.naukri.com/job-listings/ml-intern-google-1234567",
            "placeholders": [{"label": "location", "value": "Bangalore"}],
            "jobDescription": "Python, TensorFlow required.",
            "tagsAndSkills": "Python, TensorFlow",
            "jobPostingDate": "24/04/2026",
        },
        {
            "jobTitle": "Senior Engineer",
            "companyName": "Amazon",
            "jdURL": "https://www.naukri.com/job-listings/senior-eng-amazon-9999999",
            "placeholders": [{"label": "location", "value": "Hyderabad"}],
            "jobDescription": "10+ years required.",
            "tagsAndSkills": "Java, AWS",
            "jobPostingDate": "23/04/2026",
        },
    ],
}


def test_parse_naukri_job_extract():
    from claw.ingest.scrapers.naukri import _parse_job

    raw = _NAUKRI_FAKE_RESPONSE["jobDetails"][0]
    extract = _parse_job(raw)
    assert extract.title == "ML Intern"
    assert extract.company == "Google India"
    assert extract.location == "Bangalore"
    assert "naukri.com" in extract.link
    assert extract.posted_date == "2026-04-24"
    assert extract.internship_flag is True


def test_parse_naukri_missing_location():
    from claw.ingest.scrapers.naukri import _parse_job

    raw = dict(_NAUKRI_FAKE_RESPONSE["jobDetails"][0])
    raw["placeholders"] = []
    extract = _parse_job(raw)
    assert extract.location == ""


@pytest.mark.asyncio
async def test_scrape_naukri_skips_senior_titles():
    from unittest.mock import AsyncMock, MagicMock, patch

    from claw.ingest.scrapers.base import ScraperConfig
    from claw.ingest.scrapers.naukri import scrape_naukri

    fake_resp = MagicMock()
    fake_resp.json.return_value = _NAUKRI_FAKE_RESPONSE
    fake_resp.raise_for_status = MagicMock()

    fake_job = MagicMock()
    fake_job.id = "naukri-job-1"

    config = ScraperConfig(query="ML intern", location="India")

    with patch("claw.ingest.scrapers.naukri.httpx.AsyncClient") as mock_client_cls, patch(
        "claw.ingest.scrapers.naukri._persist_extracted",
        new_callable=AsyncMock,
        return_value=(fake_job, True),
    ) as mock_persist:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=fake_resp)
        mock_client_cls.return_value = mock_client

        results = await scrape_naukri(config)

    assert mock_persist.call_count == 1
    assert len(results) == 1


@pytest.mark.asyncio
async def test_scrape_naukri_handles_http_error():
    from unittest.mock import AsyncMock, MagicMock, patch

    import httpx

    from claw.ingest.scrapers.base import ScraperConfig
    from claw.ingest.scrapers.naukri import scrape_naukri

    config = ScraperConfig(query="ML intern", location="India")

    with patch("claw.ingest.scrapers.naukri.httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.HTTPError("timeout"))
        mock_client_cls.return_value = mock_client

        results = await scrape_naukri(config)

    assert results == []


# ── scrape_all_platforms ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_scrape_all_platforms_calls_both_scrapers():
    from unittest.mock import AsyncMock, patch
    from claw.ingest.scrapers import scrape_all_platforms
    from claw.ingest.scrapers.base import ScraperConfig

    config = ScraperConfig(query="ML intern", location="India")

    fake_job = object()
    jobspy_results = {"linkedin": [(fake_job, True)]}
    naukri_results = [(fake_job, False)]

    with patch("claw.ingest.scrapers.scrape_jobspy",
               new_callable=AsyncMock, return_value=jobspy_results) as mock_jobspy, \
         patch("claw.ingest.scrapers.scrape_naukri",
               new_callable=AsyncMock, return_value=naukri_results) as mock_naukri:
        results = await scrape_all_platforms(config)

    mock_jobspy.assert_awaited_once_with(config)
    mock_naukri.assert_awaited_once_with(config)
    assert "linkedin" in results
    assert "naukri" in results
    assert results["naukri"] == naukri_results


@pytest.mark.asyncio
async def test_scrape_all_platforms_skips_naukri_when_disabled():
    from unittest.mock import AsyncMock, patch
    from claw.ingest.scrapers import scrape_all_platforms
    from claw.ingest.scrapers.base import ScraperConfig

    config = ScraperConfig(query="ML intern", location="India", naukri_enabled=False)

    with patch("claw.ingest.scrapers.scrape_jobspy",
               new_callable=AsyncMock, return_value={}) as mock_jobspy, \
         patch("claw.ingest.scrapers.scrape_naukri",
               new_callable=AsyncMock) as mock_naukri:
        results = await scrape_all_platforms(config)

    mock_naukri.assert_not_awaited()
    assert "naukri" not in results


@pytest.mark.asyncio
async def test_scrape_all_platforms_skips_jobspy_when_all_disabled():
    from unittest.mock import AsyncMock, patch
    from claw.ingest.scrapers import scrape_all_platforms
    from claw.ingest.scrapers.base import ScraperConfig

    config = ScraperConfig(
        query="ML intern", location="India",
        linkedin_enabled=False, indeed_enabled=False, glassdoor_enabled=False,
    )

    with patch("claw.ingest.scrapers.scrape_jobspy",
               new_callable=AsyncMock) as mock_jobspy, \
         patch("claw.ingest.scrapers.scrape_naukri",
               new_callable=AsyncMock, return_value=[]):
        await scrape_all_platforms(config)

    mock_jobspy.assert_not_awaited()


# ── update_scraper_config ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_scraper_config_sets_field(db_session):
    from unittest.mock import patch as _patch
    from claw.models import UserProfile
    from claw.tracker.service import update_scraper_config

    profile = UserProfile(
        name="Test", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config=None,
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        updated = await update_scraper_config({"query": "data intern", "location": "Mumbai"})

    assert updated.scraper_config["query"] == "data intern"
    assert updated.scraper_config["location"] == "Mumbai"


@pytest.mark.asyncio
async def test_update_scraper_config_merges_profile_defaults_when_missing(db_session):
    from unittest.mock import patch as _patch

    from claw.models import UserProfile
    from claw.tracker.service import update_scraper_config

    profile = UserProfile(
        name="MergeTest",
        year="3rd",
        college="IIT",
        preferred_roles=["ML intern"],
        preferred_locations=["Pune"],
        excluded_roles=[],
        skill_keywords=["Python"],
        startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config=None,
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        updated = await update_scraper_config({"linkedin_enabled": False})

    assert updated.scraper_config["linkedin_enabled"] is False
    assert updated.scraper_config["location"] == "Pune"
    assert updated.scraper_config["results_per_site"] == 20
    assert updated.scraper_config["score_threshold"] == 40.0
    assert updated.scraper_config["query"]


@pytest.mark.asyncio
async def test_update_scraper_config_rejects_unknown_keys(db_session):
    from unittest.mock import patch as _patch
    from claw.models import UserProfile
    from claw.tracker.service import update_scraper_config

    profile = UserProfile(
        name="Test2", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "ML intern", "location": "India"},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="unknown key"):
            await update_scraper_config({"bad_key": "value"})


@pytest.mark.asyncio
async def test_update_scraper_config_rejects_bool_for_int_field(db_session):
    from unittest.mock import patch as _patch

    from claw.models import UserProfile
    from claw.tracker.service import update_scraper_config

    profile = UserProfile(
        name="Test3", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "ML intern", "location": "India"},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="results_per_site must be an integer"):
            await update_scraper_config({"results_per_site": True})


@pytest.mark.asyncio
async def test_update_scraper_config_rejects_non_numeric_threshold(db_session):
    from unittest.mock import patch as _patch

    from claw.models import UserProfile
    from claw.tracker.service import update_scraper_config

    profile = UserProfile(
        name="Test4", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "ML intern", "location": "India"},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="score_threshold must be a number"):
            await update_scraper_config({"score_threshold": "high"})


@pytest.mark.asyncio
async def test_update_scraper_config_rejects_non_boolean_toggle(db_session):
    from unittest.mock import patch as _patch

    from claw.models import UserProfile
    from claw.tracker.service import update_scraper_config

    profile = UserProfile(
        name="Test5", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "ML intern", "location": "India"},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    with _patch("claw.tracker.service.get_session", side_effect=lambda: _FakeGS()):
        with pytest.raises(ValueError, match="linkedin_enabled must be a boolean"):
            await update_scraper_config({"linkedin_enabled": "yes"})


# ── platform_ingest_job ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_platform_ingest_job_sends_summary(db_session):
    from unittest.mock import AsyncMock, MagicMock, patch as _patch
    from claw.models import UserProfile
    from claw.scheduler.jobs import _platform_ingest_job

    profile = UserProfile(
        name="Test", year="3rd", college="IIT",
        preferred_roles=["ML intern"], preferred_locations=["India"],
        excluded_roles=[], skill_keywords=["Python"], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "ML intern", "location": "India",
                        "results_per_site": 5, "score_threshold": 40.0,
                        "linkedin_enabled": False, "indeed_enabled": False,
                        "glassdoor_enabled": False, "naukri_enabled": False},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    fake_app = MagicMock()
    fake_app.bot.send_message = AsyncMock()

    with _patch("claw.scheduler.jobs.get_session", side_effect=lambda: _FakeGS()), \
         _patch("claw.scheduler.jobs.scrape_all_platforms",
                new_callable=AsyncMock, return_value={}) as mock_scrape:
        result = await _platform_ingest_job(fake_app)

    mock_scrape.assert_awaited_once()
    assert result.status == "completed"
    assert result.total_new == 0
    assert result.total_scanned == 0
    fake_app.bot.send_message.assert_awaited_once()
    msg_text = fake_app.bot.send_message.call_args.kwargs.get("text", "") or \
               (fake_app.bot.send_message.call_args.args[1]
                if len(fake_app.bot.send_message.call_args.args) > 1 else "")
    assert "/top" in msg_text or "scanned" in msg_text or "Platform" in msg_text


@pytest.mark.asyncio
async def test_platform_ingest_job_merges_partial_config_and_uses_threshold(db_session):
    from unittest.mock import AsyncMock, MagicMock, patch as _patch

    from claw.models import UserProfile
    from claw.scheduler.jobs import _platform_ingest_job

    profile = UserProfile(
        name="ThresholdTest",
        year="3rd",
        college="IIT",
        preferred_roles=["Platform Intern"],
        preferred_locations=["India"],
        excluded_roles=[],
        skill_keywords=["Python"],
        startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"linkedin_enabled": False, "score_threshold": 55.0},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    fake_app = MagicMock()
    fake_app.bot.send_message = AsyncMock()

    with (
        _patch("claw.scheduler.jobs.get_session", side_effect=lambda: _FakeGS()),
        _patch(
            "claw.scheduler.jobs.scrape_all_platforms",
            new_callable=AsyncMock,
            return_value={},
        ) as mock_scrape,
        _patch(
            "claw.scheduler.jobs._score_and_notify_new_jobs",
            new_callable=AsyncMock,
        ) as mock_score,
    ):
        await _platform_ingest_job(fake_app)

    config = mock_scrape.await_args.args[0]
    assert config.linkedin_enabled is False
    assert config.location == "India"
    assert config.query
    assert config.score_threshold == 55.0
    assert mock_score.await_args.kwargs["notable_threshold"] == 55.0


@pytest.mark.asyncio
async def test_platform_ingest_job_skipped_when_disabled():
    from unittest.mock import AsyncMock, MagicMock, patch as _patch
    from claw.scheduler.jobs import _platform_ingest_job

    fake_app = MagicMock()

    with _patch("claw.scheduler.jobs.settings") as mock_settings, \
         _patch("claw.scheduler.jobs.scrape_all_platforms",
                new_callable=AsyncMock) as mock_scrape:
        mock_settings.platform_ingest_enabled = False
        result = await _platform_ingest_job(fake_app)

    mock_scrape.assert_not_awaited()
    assert result.status == "skipped"
    assert result.reason == "disabled"


@pytest.mark.asyncio
async def test_platform_ingest_job_skipped_without_profile(db_session):
    from unittest.mock import AsyncMock, MagicMock, patch as _patch

    from claw.scheduler.jobs import _platform_ingest_job

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    fake_app = MagicMock()

    with (
        _patch("claw.scheduler.jobs.get_session", side_effect=lambda: _FakeGS()),
        _patch(
            "claw.scheduler.jobs.scrape_all_platforms",
            new_callable=AsyncMock,
        ) as mock_scrape,
    ):
        result = await _platform_ingest_job(fake_app)

    mock_scrape.assert_not_awaited()
    assert result.status == "skipped"
    assert result.reason == "no_profile"


def test_build_scheduler_offsets_platform_morning_job():
    from claw.scheduler.jobs import build_scheduler

    scheduler = build_scheduler(None)
    morning_job = scheduler.get_job("platform_ingest_0945")
    afternoon_job = scheduler.get_job("platform_ingest_1430")
    evening_job = scheduler.get_job("platform_ingest_2030")

    assert morning_job is not None
    assert afternoon_job is not None
    assert evening_job is not None
    assert str(morning_job.trigger).startswith("cron[")
    assert "hour='9'" in str(morning_job.trigger)
    assert "minute='45'" in str(morning_job.trigger)


# ── /scrapers command ─────────────────────────────────────────────────────────


def _make_update(text: str, user_id: int = 42):
    from unittest.mock import AsyncMock, MagicMock

    update = MagicMock()
    update.effective_user.id = user_id
    update.message.reply_text = AsyncMock()
    update.message.text = text
    return update


def _make_context(args: list[str]):
    from unittest.mock import MagicMock

    ctx = MagicMock()
    ctx.args = args
    return ctx


@pytest.mark.asyncio
async def test_scrapers_run_reports_skipped_status():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch as _patch

    from claw.notify.handlers import scrapers_command

    update = _make_update("/scrapers run")
    context = _make_context(["run"])
    msg = update.message.reply_text.return_value
    msg.edit_text = AsyncMock()

    with (
        _patch("claw.config.settings") as mock_settings,
        _patch(
            "claw.scheduler.jobs._platform_ingest_job",
            new=AsyncMock(return_value=SimpleNamespace(status="skipped", reason="disabled")),
        ),
    ):
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    msg.edit_text.assert_awaited_with("⚠️ Platform scrape skipped: platform ingest is disabled.")


@pytest.mark.asyncio
async def test_scrapers_command_shows_config(db_session):
    from unittest.mock import patch as _patch

    from claw.models import UserProfile
    from claw.notify.handlers import scrapers_command

    profile = UserProfile(
        name="Test",
        year="3rd",
        college="IIT",
        preferred_roles=[],
        preferred_locations=[],
        excluded_roles=[],
        skill_keywords=[],
        startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={
            "query": "ML_intern*(AI)",
            "location": "Bangalore_(India)",
            "results_per_site": 20,
            "score_threshold": 40.0,
            "linkedin_enabled": True,
            "indeed_enabled": True,
            "glassdoor_enabled": True,
            "naukri_enabled": True,
        },
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    update = _make_update("/scrapers")
    context = _make_context([])

    with _patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()), _patch(
        "claw.config.settings"
    ) as mock_settings:
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    update.message.reply_text.assert_awaited_once()
    text = update.message.reply_text.call_args.args[0]
    parse_mode = update.message.reply_text.call_args.kwargs["parse_mode"]
    assert parse_mode == "MarkdownV2"
    assert r"ML\_intern\*\(AI\)" in text
    assert r"Bangalore\_\(India\)" in text
    assert "40.0" in text
    assert r"40\.0" not in text


@pytest.mark.asyncio
async def test_scrapers_set_updates_config(db_session):
    from unittest.mock import AsyncMock, patch as _patch

    from claw.models import UserProfile
    from claw.notify.handlers import scrapers_command

    profile = UserProfile(
        name="Test",
        year="3rd",
        college="IIT",
        preferred_roles=[],
        preferred_locations=[],
        excluded_roles=[],
        skill_keywords=[],
        startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={
            "query": "old query",
            "location": "India",
            "results_per_site": 20,
            "score_threshold": 40.0,
            "linkedin_enabled": True,
            "indeed_enabled": True,
            "glassdoor_enabled": True,
            "naukri_enabled": True,
        },
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *a):
            pass

    update = _make_update("/scrapers set query=new query")
    context = _make_context(["set", "query=new query"])

    with _patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()), _patch(
        "claw.notify.handlers.update_scraper_config",
        new_callable=AsyncMock,
        return_value=profile,
    ) as mock_update, _patch("claw.config.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    mock_update.assert_awaited_once_with({"query": "new query"})


@pytest.mark.asyncio
async def test_scrapers_set_rejects_bad_key(db_session):
    from unittest.mock import AsyncMock, patch as _patch

    from claw.notify.handlers import scrapers_command

    update = _make_update("/scrapers set bad_key=val")
    context = _make_context(["set", "bad_key=val"])

    with _patch(
        "claw.notify.handlers.update_scraper_config",
        new_callable=AsyncMock,
        side_effect=ValueError("unknown key"),
    ) as mock_update, _patch("claw.config.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    text = update.message.reply_text.call_args.args[0]
    assert "unknown key" in text.lower() or "❌" in text
