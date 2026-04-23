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
async def test_scrape_naukri_returns_results():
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

    assert mock_persist.call_count == 2  # both jobs parsed
    assert len(results) == 2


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
