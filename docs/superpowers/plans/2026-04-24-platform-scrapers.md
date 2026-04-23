# Platform Scrapers Expansion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add LinkedIn, Indeed India, Glassdoor (via python-jobspy), and Naukri.com scrapers inside a unified `claw/ingest/scrapers/` folder, scheduled 3×/day with Telegram config commands.

**Architecture:** python-jobspy handles LinkedIn/Indeed/Glassdoor with one call returning a pandas DataFrame that maps directly to `JobExtract` (no LLM extraction cost). Naukri uses a custom httpx scraper against Naukri's internal JSON API. All scrapers call `_persist_extracted()` from `claw/ingest/url.py`, preserving the existing two-tier de-dup. A new APScheduler job runs all four platforms sequentially at 09:30, 14:30, and 20:30 IST and sends a single summary card. Search parameters live in `UserProfile.scraper_config` (JSON column) and are overridable at runtime via `/scrapers set key=value`.

**Tech Stack:** python-jobspy, httpx, pandas (brought by jobspy), APScheduler, python-telegram-bot, SQLAlchemy async, Alembic, pytest-asyncio.

---

## File Map

| Action | Path | Responsibility |
|--------|------|---------------|
| Modify | `pyproject.toml` | Add `python-jobspy>=0.1` dependency |
| Modify | `claw/config.py` | Add `platform_ingest_enabled`, `platform_score_notify_threshold` settings |
| Modify | `claw/models.py` | Add `scraper_config: Mapped[dict \| None]` column to `UserProfile` |
| Create | `migrations/versions/002_scraper_config.py` | Alembic migration — add `scraper_config` column |
| Create | `claw/ingest/scrapers/__init__.py` | Export `scrape_all_platforms()` |
| Create | `claw/ingest/scrapers/base.py` | `ScraperConfig` dataclass |
| Move | `claw/ingest/yc.py` → `claw/ingest/scrapers/yc.py` | YC scraper (unchanged logic) |
| Move | `claw/ingest/gmail.py` → `claw/ingest/scrapers/gmail.py` | Gmail scraper (unchanged logic) |
| Replace | `claw/ingest/yc.py` | One-line re-export shim |
| Replace | `claw/ingest/gmail.py` | One-line re-export shim |
| Create | `claw/ingest/scrapers/jobspy_adapter.py` | JobSpy → JobExtract adapter |
| Create | `claw/ingest/scrapers/naukri.py` | Naukri httpx scraper |
| Modify | `claw/tracker/service.py` | Add `update_scraper_config()` |
| Modify | `claw/scheduler/jobs.py` | Add `platform_ingest_job`, update YC/Gmail imports |
| Modify | `claw/notify/handlers.py` | Add `scrapers_command()` |
| Modify | `claw/notify/telegram_app.py` | Register `/scrapers` command |
| Create | `tests/test_platform_scrapers.py` | All tests for new scraper code |

---

## Task 1: Add python-jobspy dependency

**Files:**
- Modify: `pyproject.toml`

- [ ] **Step 1: Add the dependency**

In `pyproject.toml`, add `"python-jobspy>=0.1",` to the `dependencies` list after `"beautifulsoup4>=4.12",`:

```toml
    "beautifulsoup4>=4.12",
    "lxml>=5.0",
    "python-jobspy>=0.1",
```

- [ ] **Step 2: Install the package**

```bash
conda run -n openclaw pip install python-jobspy
```

Expected: successful install. python-jobspy brings pandas as a transitive dependency.

- [ ] **Step 3: Verify import works**

```bash
conda run -n openclaw python -c "import jobspy; print('jobspy ok')"
```

Expected: `jobspy ok`

- [ ] **Step 4: Commit**

```bash
git add pyproject.toml
git commit -m "chore: add python-jobspy dependency"
```

---

## Task 2: Add config settings

**Files:**
- Modify: `claw/config.py`

- [ ] **Step 1: Write the failing test**

In `tests/test_platform_scrapers.py`, create the file:

```python
"""Tests for platform scrapers: config, ScraperConfig, jobspy adapter, naukri, scheduler job."""
import pytest


# ── Config ────────────────────────────────────────────────────────────────────

def test_platform_ingest_enabled_defaults_true():
    from claw.config import settings
    assert settings.platform_ingest_enabled is True


def test_platform_score_notify_threshold_defaults_40():
    from claw.config import settings
    assert settings.platform_score_notify_threshold == 40.0
```

- [ ] **Step 2: Run to confirm it fails**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py::test_platform_ingest_enabled_defaults_true -v
```

Expected: `AttributeError: 'Settings' object has no attribute 'platform_ingest_enabled'`

- [ ] **Step 3: Add the settings to `claw/config.py`**

After the `# Backup` section in `claw/config.py`, add:

```python
    # Platform scrapers
    platform_ingest_enabled: bool = True
    platform_score_notify_threshold: float = 40.0
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py::test_platform_ingest_enabled_defaults_true tests/test_platform_scrapers.py::test_platform_score_notify_threshold_defaults_40 -v
```

Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add claw/config.py tests/test_platform_scrapers.py
git commit -m "feat: add platform_ingest_enabled and platform_score_notify_threshold settings"
```

---

## Task 3: Add `scraper_config` column to `UserProfile` + migration

**Files:**
- Modify: `claw/models.py`
- Create: `migrations/versions/002_scraper_config.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_platform_scrapers.py`:

```python
# ── UserProfile.scraper_config ────────────────────────────────────────────────

def test_user_profile_has_scraper_config_field():
    from claw.models import UserProfile
    assert hasattr(UserProfile, "scraper_config")


@pytest.mark.asyncio
async def test_scraper_config_nullable(db_session):
    from claw.models import UserProfile
    profile = UserProfile(
        name="Test", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
    )
    db_session.add(profile)
    await db_session.flush()
    assert profile.scraper_config is None
```

Note: this test uses the `db_session` fixture from `tests/conftest.py`.

- [ ] **Step 2: Run to confirm it fails**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py::test_user_profile_has_scraper_config_field -v
```

Expected: `AssertionError` (field does not exist yet).

- [ ] **Step 3: Add column to `UserProfile` in `claw/models.py`**

In `claw/models.py`, find the `UserProfile` class. After the `resume_path` line, add:

```python
    resume_path: Mapped[str] = mapped_column(String, default="resume/master_resume.yaml")
    scraper_config: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
```

- [ ] **Step 4: Create migration file**

Create `migrations/versions/002_scraper_config.py`:

```python
"""add scraper_config to user_profile

Revision ID: 002
Revises: 001
Create Date: 2026-04-24

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "user_profile",
        sa.Column("scraper_config", sa.JSON, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("user_profile", "scraper_config")
```

- [ ] **Step 5: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py::test_user_profile_has_scraper_config_field tests/test_platform_scrapers.py::test_scraper_config_nullable -v
```

Expected: `2 passed`

- [ ] **Step 6: Apply the migration**

```bash
conda run -n openclaw make migrate
```

Expected: `Running upgrade 001 -> 002`

- [ ] **Step 7: Commit**

```bash
git add claw/models.py migrations/versions/002_scraper_config.py
git commit -m "feat: add scraper_config JSON column to UserProfile"
```

---

## Task 4: Create `claw/ingest/scrapers/` package with `base.py`

**Files:**
- Create: `claw/ingest/scrapers/__init__.py` (empty for now)
- Create: `claw/ingest/scrapers/base.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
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
    profile = SimpleNamespace(
        skill_keywords=[], preferred_roles=[], preferred_locations=[]
    )
    cfg = ScraperConfig.from_profile(profile)
    assert cfg.location == "India"
    assert cfg.query == "software intern"
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py::test_scraper_config_defaults -v
```

Expected: `ModuleNotFoundError: No module named 'claw.ingest.scrapers'`

- [ ] **Step 3: Create `claw/ingest/scrapers/__init__.py`** (empty placeholder)

```python
```

- [ ] **Step 4: Create `claw/ingest/scrapers/base.py`**

```python
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


@dataclass
class ScraperConfig:
    query: str
    location: str
    results_per_site: int = 20
    score_threshold: float = 40.0
    linkedin_enabled: bool = True
    indeed_enabled: bool = True
    glassdoor_enabled: bool = True
    naukri_enabled: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ScraperConfig":
        valid = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in valid})

    @classmethod
    def from_profile(cls, profile: object) -> "ScraperConfig":
        skills: list[str] = getattr(profile, "skill_keywords", []) or []
        roles: list[str] = getattr(profile, "preferred_roles", []) or []
        locations: list[str] = getattr(profile, "preferred_locations", []) or []

        terms = list(dict.fromkeys(roles + skills))[:6]
        query = " OR ".join(f'"{t}"' for t in terms) if terms else "software intern"
        location = locations[0] if locations else "India"

        return cls(query=query, location=location)
```

- [ ] **Step 5: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "scraper_config" -v
```

Expected: `4 passed`

- [ ] **Step 6: Commit**

```bash
git add claw/ingest/scrapers/ tests/test_platform_scrapers.py
git commit -m "feat: add claw/ingest/scrapers/ package with ScraperConfig base"
```

---

## Task 5: Move `yc.py` and `gmail.py` into `scrapers/`, add re-export shims

**Files:**
- Create: `claw/ingest/scrapers/yc.py` (moved content)
- Create: `claw/ingest/scrapers/gmail.py` (moved content)
- Modify: `claw/ingest/yc.py` (re-export shim)
- Modify: `claw/ingest/gmail.py` (re-export shim)
- Modify: `claw/scheduler/jobs.py` (update imports)

- [ ] **Step 1: Copy `yc.py` content to new location**

Copy the full content of `claw/ingest/yc.py` into `claw/ingest/scrapers/yc.py` unchanged.

- [ ] **Step 2: Copy `gmail.py` content to new location**

Copy the full content of `claw/ingest/gmail.py` into `claw/ingest/scrapers/gmail.py` unchanged.

- [ ] **Step 3: Replace `claw/ingest/yc.py` with a re-export shim**

```python
# Re-export shim — content moved to claw/ingest/scrapers/yc
from claw.ingest.scrapers.yc import scrape_yc_jobs as scrape_yc_jobs

__all__ = ["scrape_yc_jobs"]
```

- [ ] **Step 4: Replace `claw/ingest/gmail.py` with a re-export shim**

```python
# Re-export shim — content moved to claw/ingest/scrapers/gmail
from claw.ingest.scrapers.gmail import auth as auth
from claw.ingest.scrapers.gmail import scrape_gmail_jobs as scrape_gmail_jobs

__all__ = ["auth", "scrape_gmail_jobs"]
```

- [ ] **Step 5: Update imports in `claw/scheduler/jobs.py`**

Find these two lines in `claw/scheduler/jobs.py`:

```python
    from claw.ingest.yc import scrape_yc_jobs
```
```python
    from claw.ingest.gmail import scrape_gmail_jobs
```

Replace them with:

```python
    from claw.ingest.scrapers.yc import scrape_yc_jobs
```
```python
    from claw.ingest.scrapers.gmail import scrape_gmail_jobs
```

- [ ] **Step 6: Run the full existing test suite to confirm nothing broke**

```bash
conda run -n openclaw pytest tests/ -v --ignore=tests/test_platform_scrapers.py
```

Expected: same pass count as before (all green).

- [ ] **Step 7: Commit**

```bash
git add claw/ingest/scrapers/yc.py claw/ingest/scrapers/gmail.py claw/ingest/yc.py claw/ingest/gmail.py claw/scheduler/jobs.py
git commit -m "refactor: move yc.py and gmail.py into claw/ingest/scrapers/"
```

---

## Task 6: Implement + test `jobspy_adapter.py`

**Files:**
- Create: `claw/ingest/scrapers/jobspy_adapter.py`
- Modify: `tests/test_platform_scrapers.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
# ── JobSpy adapter ────────────────────────────────────────────────────────────

def _make_jobspy_row(**overrides):
    """Build a fake pandas-style Series (dict) for jobspy output."""
    import math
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

    config = ScraperConfig(query="ML intern", location="India", linkedin_enabled=True,
                           indeed_enabled=False, glassdoor_enabled=False)

    with patch("claw.ingest.scrapers.jobspy_adapter.scrape_jobs", return_value=fake_df) as mock_scrape, \
         patch("claw.ingest.scrapers.jobspy_adapter._persist_extracted",
               new_callable=AsyncMock, return_value=(fake_job, True)) as mock_persist:
        results = await scrape_jobspy(config)

    mock_scrape.assert_called_once()
    mock_persist.assert_called_once()
    assert results == {"linkedin": [(fake_job, True)]}
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "jobspy" -v
```

Expected: `ModuleNotFoundError: No module named 'claw.ingest.scrapers.jobspy_adapter'`

- [ ] **Step 3: Create `claw/ingest/scrapers/jobspy_adapter.py`**

```python
import logging
from datetime import date, datetime

from claw.ingest.url import _persist_extracted
from claw.models import Job
from claw.schemas import JobExtract

from .base import ScraperConfig

logger = logging.getLogger(__name__)


def _str_or_empty(val: object) -> str:
    if val is None:
        return ""
    try:
        import math
        if isinstance(val, float) and math.isnan(val):
            return ""
    except Exception:
        pass
    return str(val)


def _map_row_to_job_extract(row: dict) -> JobExtract:
    job_type = row.get("job_type") or []
    if isinstance(job_type, str):
        job_type = [job_type]
    internship_flag = any("intern" in str(t).lower() for t in (job_type or []))

    posted_date: str | None = None
    raw_date = row.get("date_posted")
    if raw_date is not None:
        if isinstance(raw_date, (datetime, date)):
            posted_date = raw_date.strftime("%Y-%m-%d")
        elif isinstance(raw_date, str) and raw_date:
            posted_date = raw_date

    return JobExtract(
        company=_str_or_empty(row.get("company")),
        title=_str_or_empty(row.get("title")),
        description=_str_or_empty(row.get("description")),
        location=_str_or_empty(row.get("location")),
        link=_str_or_empty(row.get("job_url")),
        internship_flag=internship_flag,
        extracted_skills=[],
        posted_date=posted_date,
    )


async def scrape_jobspy(config: ScraperConfig) -> dict[str, list[tuple[Job, bool]]]:
    """
    Scrape LinkedIn, Indeed, and/or Glassdoor via python-jobspy.
    Returns results grouped by site name.
    """
    from jobspy import scrape_jobs

    enabled_sites = []
    if config.linkedin_enabled:
        enabled_sites.append("linkedin")
    if config.indeed_enabled:
        enabled_sites.append("indeed")
    if config.glassdoor_enabled:
        enabled_sites.append("glassdoor")

    if not enabled_sites:
        return {}

    try:
        df = scrape_jobs(
            site_name=enabled_sites,
            search_term=config.query,
            location=config.location,
            results_wanted=config.results_per_site,
        )
    except Exception as exc:
        logger.error("jobspy scrape failed: %s", exc)
        return {}

    results: dict[str, list[tuple[Job, bool]]] = {site: [] for site in enabled_sites}

    for _, row in df.iterrows():
        site = str(row.get("site", "unknown"))
        url = _str_or_empty(row.get("job_url"))
        if not url:
            continue
        try:
            extracted = _map_row_to_job_extract(dict(row))
            job, is_new = await _persist_extracted(
                extracted, html="", link=url, source=site, original_ref=url
            )
            results.setdefault(site, []).append((job, is_new))
        except Exception as exc:
            logger.warning("Failed to persist jobspy job %s: %s", url[:80], exc)

    return results
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "jobspy" -v
```

Expected: `4 passed`

- [ ] **Step 5: Commit**

```bash
git add claw/ingest/scrapers/jobspy_adapter.py tests/test_platform_scrapers.py
git commit -m "feat: add jobspy_adapter.py for LinkedIn/Indeed/Glassdoor scraping"
```

---

## Task 7: Implement + test `naukri.py`

**Files:**
- Create: `claw/ingest/scrapers/naukri.py`
- Modify: `tests/test_platform_scrapers.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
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
            "jobTitle": "Senior Engineer",  # should be filtered by scorer, not scraper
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

    with patch("claw.ingest.scrapers.naukri.httpx.AsyncClient") as mock_client_cls, \
         patch("claw.ingest.scrapers.naukri._persist_extracted",
               new_callable=AsyncMock, return_value=(fake_job, True)) as mock_persist:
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
    from claw.ingest.scrapers.base import ScraperConfig
    from claw.ingest.scrapers.naukri import scrape_naukri
    import httpx

    config = ScraperConfig(query="ML intern", location="India")

    with patch("claw.ingest.scrapers.naukri.httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.HTTPError("timeout"))
        mock_client_cls.return_value = mock_client

        results = await scrape_naukri(config)

    assert results == []
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "naukri" -v
```

Expected: `ModuleNotFoundError: No module named 'claw.ingest.scrapers.naukri'`

- [ ] **Step 3: Create `claw/ingest/scrapers/naukri.py`**

```python
import logging
from datetime import datetime

import httpx

from claw.ingest.url import _persist_extracted
from claw.models import Job
from claw.schemas import JobExtract

from .base import ScraperConfig

logger = logging.getLogger(__name__)

_NAUKRI_SEARCH_URL = "https://www.naukri.com/jobapi/v4/search"
_NAUKRI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Appid": "109",
    "Systemid": "Naukri",
    "Accept": "application/json",
}
_INTERN_SIGNALS = {"intern", "internship", "trainee", "fresher", "entry level"}


def _parse_job(raw: dict) -> JobExtract:
    title: str = raw.get("jobTitle", "")
    company: str = raw.get("companyName", "")
    description: str = raw.get("jobDescription", "") or ""
    url: str = raw.get("jdURL", "")

    location = ""
    for ph in raw.get("placeholders", []):
        if ph.get("label", "").lower() == "location":
            location = ph.get("value", "")
            break

    internship_flag = any(s in title.lower() for s in _INTERN_SIGNALS)

    posted_date: str | None = None
    raw_date = raw.get("jobPostingDate", "")
    if raw_date:
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d %b %Y"):
            try:
                posted_date = datetime.strptime(raw_date, fmt).strftime("%Y-%m-%d")
                break
            except ValueError:
                continue

    return JobExtract(
        company=company,
        title=title,
        description=description,
        location=location,
        link=url,
        internship_flag=internship_flag,
        extracted_skills=[],
        posted_date=posted_date,
    )


async def scrape_naukri(config: ScraperConfig) -> list[tuple[Job, bool]]:
    """Scrape Naukri.com via its internal JSON search API."""
    params = {
        "noOfResults": config.results_per_site,
        "urlType": "search_by_key_loc",
        "searchType": "adv",
        "keyword": config.query,
        "location": config.location,
        "k": config.query,
        "l": config.location,
    }

    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(_NAUKRI_SEARCH_URL, params=params, headers=_NAUKRI_HEADERS)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.error("Naukri scrape failed: %s", exc)
        return []

    job_list = data.get("jobDetails", [])
    results: list[tuple[Job, bool]] = []

    for raw in job_list:
        url = raw.get("jdURL", "")
        if not url:
            continue
        try:
            extracted = _parse_job(raw)
            job, is_new = await _persist_extracted(
                extracted, html="", link=url, source="naukri", original_ref=url
            )
            results.append((job, is_new))
        except Exception as exc:
            logger.warning("Failed to persist Naukri job %s: %s", url[:80], exc)

    return results
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "naukri" -v
```

Expected: `4 passed`

- [ ] **Step 5: Commit**

```bash
git add claw/ingest/scrapers/naukri.py tests/test_platform_scrapers.py
git commit -m "feat: add naukri.py scraper for Naukri.com"
```

---

## Task 8: Implement + test `scrape_all_platforms()` in `__init__.py`

**Files:**
- Modify: `claw/ingest/scrapers/__init__.py`
- Modify: `tests/test_platform_scrapers.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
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
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "scrape_all_platforms" -v
```

Expected: `ImportError` or `AttributeError` (function not in `__init__.py` yet).

- [ ] **Step 3: Implement `claw/ingest/scrapers/__init__.py`**

```python
from claw.ingest.scrapers.base import ScraperConfig
from claw.ingest.scrapers.jobspy_adapter import scrape_jobspy
from claw.ingest.scrapers.naukri import scrape_naukri
from claw.models import Job

__all__ = ["ScraperConfig", "scrape_all_platforms", "scrape_jobspy", "scrape_naukri"]


async def scrape_all_platforms(
    config: ScraperConfig,
) -> dict[str, list[tuple[Job, bool]]]:
    """
    Run all enabled platform scrapers sequentially.
    Returns results keyed by site name: 'linkedin', 'indeed', 'glassdoor', 'naukri'.
    """
    results: dict[str, list[tuple[Job, bool]]] = {}

    if config.linkedin_enabled or config.indeed_enabled or config.glassdoor_enabled:
        jobspy_results = await scrape_jobspy(config)
        results.update(jobspy_results)

    if config.naukri_enabled:
        results["naukri"] = await scrape_naukri(config)

    return results
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "scrape_all_platforms" -v
```

Expected: `3 passed`

- [ ] **Step 5: Commit**

```bash
git add claw/ingest/scrapers/__init__.py tests/test_platform_scrapers.py
git commit -m "feat: implement scrape_all_platforms() orchestrator"
```

---

## Task 9: Add `update_scraper_config()` to `tracker/service.py`

**Files:**
- Modify: `claw/tracker/service.py`
- Modify: `tests/test_platform_scrapers.py`

The spec requires that `UserProfile.scraper_config` is only written via a service function (never directly). This function also seeds `scraper_config` from profile fields if it is `None`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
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
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "update_scraper_config" -v
```

Expected: `ImportError: cannot import name 'update_scraper_config'`

- [ ] **Step 3: Add `update_scraper_config()` to `claw/tracker/service.py`**

At the bottom of `claw/tracker/service.py`, add:

```python
@retry_on_lock()
async def update_scraper_config(updates: dict) -> "UserProfile":
    from claw.ingest.scrapers.base import ScraperConfig
    from claw.models import UserProfile

    valid_keys = set(ScraperConfig.__dataclass_fields__.keys())
    unknown = set(updates.keys()) - valid_keys
    if unknown:
        raise ValueError(f"unknown key(s): {sorted(unknown)}. Valid: {sorted(valid_keys)}")

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        if profile is None:
            raise ValueError("No UserProfile found. Run /start first.")
        current = dict(profile.scraper_config) if profile.scraper_config else {}
        current.update(updates)
        profile.scraper_config = current
        return profile
```

Also add `select` to the imports if not present — it is already imported at the top of `tracker/service.py`.

- [ ] **Step 4: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "update_scraper_config" -v
```

Expected: `2 passed`

- [ ] **Step 5: Update `/start` handler to seed `scraper_config` when creating a new profile**

In `claw/notify/handlers.py`, find the section inside `start()` where a new `UserProfile` is created:

```python
            async with get_session() as session:
                new_profile = UserProfile(**p.model_dump())
                session.add(new_profile)
```

Replace with:

```python
            from claw.ingest.scrapers.base import ScraperConfig
            async with get_session() as session:
                new_profile = UserProfile(**p.model_dump())
                new_profile.scraper_config = ScraperConfig.from_profile(new_profile).to_dict()
                session.add(new_profile)
```

- [ ] **Step 6: Run full test suite**

```bash
conda run -n openclaw pytest tests/ -v
```

Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add claw/tracker/service.py claw/notify/handlers.py tests/test_platform_scrapers.py
git commit -m "feat: add update_scraper_config() and seed scraper_config at /start"
```

---

## Task 10: Add `platform_ingest_job` to scheduler

**Files:**
- Modify: `claw/scheduler/jobs.py`
- Modify: `tests/test_platform_scrapers.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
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
        await _platform_ingest_job(fake_app)

    mock_scrape.assert_awaited_once()
    fake_app.bot.send_message.assert_awaited_once()
    msg_text = fake_app.bot.send_message.call_args.kwargs.get("text", "") or \
               fake_app.bot.send_message.call_args.args[1] if \
               fake_app.bot.send_message.call_args.args else ""
    assert "/top" in msg_text or "scanned" in msg_text or "Platform" in msg_text


@pytest.mark.asyncio
async def test_platform_ingest_job_skipped_when_disabled():
    from unittest.mock import AsyncMock, MagicMock, patch as _patch
    from claw.scheduler.jobs import _platform_ingest_job

    fake_app = MagicMock()

    with _patch("claw.config.settings") as mock_settings, \
         _patch("claw.scheduler.jobs.scrape_all_platforms",
                new_callable=AsyncMock) as mock_scrape:
        mock_settings.platform_ingest_enabled = False
        await _platform_ingest_job(fake_app)

    mock_scrape.assert_not_awaited()
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "platform_ingest_job" -v
```

Expected: `ImportError: cannot import name '_platform_ingest_job'`

- [ ] **Step 3: Add the job and scheduler registration to `claw/scheduler/jobs.py`**

After the existing imports at the top of `claw/scheduler/jobs.py`, add this import:

```python
from claw.ingest.scrapers import ScraperConfig, scrape_all_platforms
```

Then add the job function after `_gmail_ingest_scan`:

```python
async def _platform_ingest_job(app) -> None:
    if not settings.platform_ingest_enabled:
        return

    from claw.models import UserProfile
    from claw.notify.formatting import _escape
    from claw.scoring.rules import score_job

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
    if profile is None:
        logger.warning("platform_ingest: no UserProfile found, skipping")
        return

    raw_cfg = profile.scraper_config or {}
    config = ScraperConfig.from_dict(raw_cfg) if raw_cfg else ScraperConfig.from_profile(profile)

    logger.info("Platform ingest starting with query=%r location=%r", config.query, config.location)
    all_results = await scrape_all_platforms(config)

    # Score new jobs
    new_jobs = [job for jobs in all_results.values() for job, is_new in jobs if is_new]
    await _score_and_notify_new_jobs(new_jobs, app, "🌐 Platform scan:")

    # Build summary card
    now_ist = datetime.now(ZoneInfo(settings.timezone)).strftime("%H:%M IST")
    lines = [f"*Platform Scrape — {now_ist}*"]
    total_new = 0
    for site, jobs_list in all_results.items():
        n_new = sum(1 for _, is_new in jobs_list if is_new)
        n_total = len(jobs_list)
        total_new += n_new
        lines.append(f"{site.capitalize():<10} → {n_new:>2} new  ({n_total} scanned)")

    lines.append("")
    lines.append(f"{total_new} new jobs added — /top to view ranked results")

    if app:
        try:
            await app.bot.send_message(
                chat_id=settings.telegram_allowed_user_id,
                text="\n".join(lines),
            )
        except Exception:
            logger.exception("Failed to send platform ingest summary")
```

Then in `build_scheduler()`, add three cron jobs after the YC jobs:

```python
    # Platform scraper 3× per day: 09:30, 14:30, 20:30 local time
    scheduler.add_job(
        _platform_ingest_job,
        trigger="cron",
        hour=9,
        minute=30,
        id="platform_ingest_0930",
        args=[app],
    )
    scheduler.add_job(
        _platform_ingest_job,
        trigger="cron",
        hour=14,
        minute=30,
        id="platform_ingest_1430",
        args=[app],
    )
    scheduler.add_job(
        _platform_ingest_job,
        trigger="cron",
        hour=20,
        minute=30,
        id="platform_ingest_2030",
        args=[app],
    )
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "platform_ingest_job" -v
```

Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add claw/scheduler/jobs.py tests/test_platform_scrapers.py
git commit -m "feat: add platform_ingest_job scheduler (3x/day)"
```

---

## Task 11: Add `/scrapers` command to handlers + register in `telegram_app.py`

**Files:**
- Modify: `claw/notify/handlers.py`
- Modify: `claw/notify/telegram_app.py`
- Modify: `tests/test_platform_scrapers.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_platform_scrapers.py`:

```python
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
async def test_scrapers_command_shows_config(db_session):
    from unittest.mock import patch as _patch, AsyncMock, MagicMock
    from claw.models import UserProfile
    from claw.notify.handlers import scrapers_command

    profile = UserProfile(
        name="Test", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "ML intern", "location": "India",
                        "results_per_site": 20, "score_threshold": 40.0,
                        "linkedin_enabled": True, "indeed_enabled": True,
                        "glassdoor_enabled": True, "naukri_enabled": True},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    update = _make_update("/scrapers")
    context = _make_context([])

    with _patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()), \
         _patch("claw.config.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    update.message.reply_text.assert_awaited_once()
    text = update.message.reply_text.call_args.args[0]
    assert "ML intern" in text


@pytest.mark.asyncio
async def test_scrapers_set_updates_config(db_session):
    from unittest.mock import patch as _patch, AsyncMock, MagicMock
    from claw.models import UserProfile
    from claw.notify.handlers import scrapers_command

    profile = UserProfile(
        name="Test", year="3rd", college="IIT",
        preferred_roles=[], preferred_locations=[],
        excluded_roles=[], skill_keywords=[], startup_themes=[],
        resume_path="resume/test.yaml",
        scraper_config={"query": "old query", "location": "India",
                        "results_per_site": 20, "score_threshold": 40.0,
                        "linkedin_enabled": True, "indeed_enabled": True,
                        "glassdoor_enabled": True, "naukri_enabled": True},
    )
    db_session.add(profile)
    await db_session.flush()

    class _FakeGS:
        async def __aenter__(self): return db_session
        async def __aexit__(self, *a): pass

    update = _make_update("/scrapers set query=new query")
    context = _make_context(["set", "query=new query"])

    with _patch("claw.notify.handlers.get_session", side_effect=lambda: _FakeGS()), \
         _patch("claw.notify.handlers.update_scraper_config",
                new_callable=AsyncMock, return_value=profile) as mock_update, \
         _patch("claw.config.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    mock_update.assert_awaited_once_with({"query": "new query"})


@pytest.mark.asyncio
async def test_scrapers_set_rejects_bad_key(db_session):
    from unittest.mock import patch as _patch, AsyncMock
    from claw.notify.handlers import scrapers_command

    update = _make_update("/scrapers set bad_key=val")
    context = _make_context(["set", "bad_key=val"])

    with _patch("claw.notify.handlers.update_scraper_config",
                new_callable=AsyncMock, side_effect=ValueError("unknown key")) as mock_update, \
         _patch("claw.config.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 42
        await scrapers_command(update, context)

    text = update.message.reply_text.call_args.args[0]
    assert "unknown key" in text.lower() or "❌" in text
```

- [ ] **Step 2: Run to confirm they fail**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "scrapers_command" -v
```

Expected: `ImportError: cannot import name 'scrapers_command'`

- [ ] **Step 3: Add `scrapers_command()` to `claw/notify/handlers.py`**

Add this import near the top of handlers.py (with other tracker imports):

```python
from claw.tracker.service import (
    create_pending_action,
    log_event,
    transition_stage,
    update_scraper_config,
    update_submission_status,
)
```

Then add the handler function at the end of `handlers.py` (before or after `digest_command`):

```python
async def scrapers_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    args = context.args or []

    # /scrapers run — trigger a manual scrape immediately
    if args and args[0] == "run":
        from claw.scheduler.jobs import _platform_ingest_job
        msg = await update.message.reply_text("⏳ Running platform scrape…")
        try:
            await _platform_ingest_job(context.application)
            await msg.edit_text("✅ Platform scrape complete. Use /top to see results.")
        except Exception as exc:
            await msg.edit_text(f"❌ Scrape failed: {exc}")
        return

    # /scrapers set key=value
    if args and args[0] == "set":
        rest = " ".join(args[1:])
        if "=" not in rest:
            await update.message.reply_text("Usage: /scrapers set key=value")
            return
        key, _, value = rest.partition("=")
        key = key.strip()
        value = value.strip()

        # Coerce booleans and numbers
        coerced: object = value
        if value.lower() in ("true", "1"):
            coerced = True
        elif value.lower() in ("false", "0"):
            coerced = False
        else:
            try:
                coerced = int(value)
            except ValueError:
                try:
                    coerced = float(value)
                except ValueError:
                    coerced = value

        try:
            await update_scraper_config({key: coerced})
            await update.message.reply_text(f"✅ Set {key} = {coerced!r}")
        except ValueError as exc:
            await update.message.reply_text(f"❌ {exc}")
        return

    # /scrapers — show current config
    async with get_session() as session:
        from claw.models import UserProfile
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await update.message.reply_text("No profile found. Run /start first.")
        return

    cfg = profile.scraper_config or {}
    if not cfg:
        await update.message.reply_text(
            "No scraper config yet. Run /start to seed from your profile."
        )
        return

    lines = ["*Scraper Config*", ""]
    bool_emoji = {True: "✅", False: "❌"}
    lines.append(f"Query: `{cfg.get('query', '')}`")
    lines.append(f"Location: `{cfg.get('location', '')}`")
    lines.append(f"Results/site: `{cfg.get('results_per_site', 20)}`")
    lines.append(f"Score threshold: `{cfg.get('score_threshold', 40)}`")
    lines.append("")
    lines.append(f"LinkedIn:  {bool_emoji.get(cfg.get('linkedin_enabled', True), '?')}")
    lines.append(f"Indeed:    {bool_emoji.get(cfg.get('indeed_enabled', True), '?')}")
    lines.append(f"Glassdoor: {bool_emoji.get(cfg.get('glassdoor_enabled', True), '?')}")
    lines.append(f"Naukri:    {bool_emoji.get(cfg.get('naukri_enabled', True), '?')}")
    lines.append("")
    lines.append("_/scrapers set key=value to change · /scrapers run to trigger now_")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
```

- [ ] **Step 4: Register the command in `claw/notify/telegram_app.py`**

In `claw/notify/telegram_app.py`, extend the existing import block to include `scrapers_command`:

```python
from claw.notify.handlers import (
    apply_command,
    digest_command,
    followups_command,
    help_command,
    ingest_command,
    ingest_html_command,
    list_command,
    pack_command,
    profile_command,
    restore_command,
    scrapers_command,
    start,
    status_command,
    top_command,
)
```

And add the handler registration after the `ingest_html` line:

```python
    app.add_handler(CommandHandler("ingest_html", ingest_html_command))
    app.add_handler(CommandHandler("scrapers", scrapers_command))
```

- [ ] **Step 5: Run tests to confirm they pass**

```bash
conda run -n openclaw pytest tests/test_platform_scrapers.py -k "scrapers_command" -v
```

Expected: `3 passed`

- [ ] **Step 6: Run the full test suite**

```bash
conda run -n openclaw pytest tests/ -v
```

Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add claw/notify/handlers.py claw/notify/telegram_app.py tests/test_platform_scrapers.py
git commit -m "feat: add /scrapers command for runtime scraper config"
```

---

## Final Verification

- [ ] **Run the full test suite one last time**

```bash
conda run -n openclaw pytest tests/ -v
```

Expected: all tests pass.

- [ ] **Smoke-test the bot starts without error**

```bash
conda run -n openclaw python -c "
from claw.ingest.scrapers import ScraperConfig, scrape_all_platforms
from claw.ingest.scrapers.base import ScraperConfig
cfg = ScraperConfig(query='ML intern', location='India')
print('ScraperConfig ok:', cfg)
from claw.scheduler.jobs import build_scheduler
print('Scheduler import ok')
print('All imports OK')
"
```

Expected: prints all three OK lines with no import errors.

- [ ] **Install Playwright chromium (required for JobSpy LinkedIn/Glassdoor)**

```bash
conda run -n openclaw playwright install chromium
```

Expected: Chromium downloaded and installed.

- [ ] **Final commit (if any outstanding changes)**

```bash
git add -p
git commit -m "chore: finalize platform scrapers implementation"
```
