# Platform Scrapers Expansion — Design Spec

**Date:** 2026-04-24
**Status:** Approved

## Overview

Expand job ingestion to cover LinkedIn, Indeed India, Glassdoor, and Naukri.com. All scrapers (including the existing YC and Gmail ones) live in a unified `claw/ingest/scrapers/` folder. A new APScheduler job runs all four platforms 3×/day and sends a single summary card to Telegram. Search parameters default from the user's profile but are overridable at runtime via Telegram commands.

---

## Folder Structure

```
claw/ingest/scrapers/
├── __init__.py          # exports scrape_all_platforms()
├── base.py              # ScrapeResult dataclass, ScraperConfig dataclass
├── jobspy_adapter.py    # LinkedIn + Indeed India + Glassdoor via python-jobspy
├── naukri.py            # Naukri.com via httpx + internal JSON API
├── yc.py                # moved from claw/ingest/yc.py
└── gmail.py             # moved from claw/ingest/gmail.py
```

`claw/ingest/url.py` stays in place — it is the shared fetch + de-dup + persist layer, not a scraper.

Old paths (`claw/ingest/yc.py`, `claw/ingest/gmail.py`) become one-line re-exports so nothing breaks at existing import sites before they are updated.

---

## Components

### `base.py`

```python
@dataclass
class ScraperConfig:
    query: str                    # e.g. "ML intern OR software engineering intern"
    location: str                 # e.g. "India"
    results_per_site: int = 20
    score_threshold: float = 40.0
    linkedin_enabled: bool = True
    indeed_enabled: bool = True
    glassdoor_enabled: bool = True
    naukri_enabled: bool = True
```

### `jobspy_adapter.py`

- Calls `jobspy.scrape_jobs(site_name=[enabled_sites], search_term=config.query, location=config.location, results_wanted=config.results_per_site)`
- Maps each row to `JobExtract` (see mapping table below)
- Calls `_persist_extracted()` directly — **no LLM extraction** since data is already structured
- Returns `list[tuple[Job, bool]]` — same signature as `scrape_yc_jobs()`

### `naukri.py`

- Hits Naukri's internal JSON API: `GET https://www.naukri.com/jobapi/v4/search?keyword=<query>&location=<location>&noOfResults=<n>`
- Parses JSON response, maps fields to `JobExtract`
- Calls `_persist_extracted()` with `source="naukri"`
- Returns `list[tuple[Job, bool]]` — same signature as `scrape_yc_jobs()`

### `__init__.py` — `scrape_all_platforms()`

```python
async def scrape_all_platforms(config: ScraperConfig) -> dict[str, list[tuple[Job, bool]]]:
    results = {}
    if config.linkedin_enabled or config.indeed_enabled or config.glassdoor_enabled:
        results |= await scrape_jobspy(config)
    if config.naukri_enabled:
        results["naukri"] = await scrape_naukri(config)
    return results
```

Runs sequentially (not parallel) to avoid simultaneous rate-limit pressure across platforms.

---

## JobSpy → JobExtract Field Mapping

| JobSpy field | JobExtract field | Notes |
|---|---|---|
| `title` | `title` | direct |
| `company` | `company` | direct |
| `description` | `description` | direct |
| `location` (city/state/country) | `location` | joined to comma-separated string |
| `job_url` | `link` | direct |
| `date_posted` | `posted_date` | ISO 8601 string |
| `job_type == "internship"` | `internship_flag` | boolean |
| — | `extracted_skills` | left empty; LLM scorer handles semantic matching |

---

## Config & Database

### `UserProfile.scraper_config` — new JSON column

Default value (seeded at `/start` from existing profile fields):

```json
{
  "query": "<skills joined as OR query>",
  "location": "India",
  "results_per_site": 20,
  "score_threshold": 40,
  "linkedin_enabled": true,
  "indeed_enabled": true,
  "glassdoor_enabled": true,
  "naukri_enabled": true
}
```

Migration: `migrations/versions/002_scraper_config.py` — adds nullable `scraper_config JSON` column to `user_profile`.

### `.env` / `config.py` additions

| Setting | Type | Default | Purpose |
|---|---|---|---|
| `platform_ingest_enabled` | bool | True | Master switch for all platform scrapers |
| `platform_score_notify_threshold` | float | 40.0 | Minimum score for individual job notification |

---

## Scheduler

One new APScheduler job added in `claw/scheduler/jobs.py`:

```python
scheduler.add_job(
    platform_ingest_job,
    CronTrigger(hour="9,14,20", minute=30, timezone="Asia/Kolkata"),
    id="platform_ingest",
    max_instances=1,
)
```

`platform_ingest_job()`:
1. Load `UserProfile.scraper_config` from DB → `ScraperConfig`
2. Call `scrape_all_platforms(config)`
3. For each new job above threshold: call `score_job()` then `_score_and_notify_new_jobs()` (reusing existing YC helper)
4. Send one **summary card** to Telegram:

```
Platform Scrape — 14:30 IST
LinkedIn  →  3 new  (20 scanned)
Indeed    →  5 new  (20 scanned)
Glassdoor →  1 new  (20 scanned)
Naukri    →  9 new  (20 scanned)

18 new jobs added — /top to view ranked results
```

---

## Telegram Commands

Two new commands added to `claw/notify/handlers.py`:

| Command | Handler | Flow |
|---|---|---|
| `/scrapers` | `scrapers_command()` | Show current `scraper_config` as a formatted card |
| `/scrapers set key=value` | `scrapers_command()` | Parse `key=value`, validate key is in `ScraperConfig` fields, update `UserProfile.scraper_config` in DB |
| `/scrapers run` | `scrapers_command()` | Immediately trigger `platform_ingest_job()` outside scheduler |

Validation: unknown keys → error message listing valid keys. Boolean values accept `true/false/1/0`. Numeric values validated as `int` or `float`.

---

## Data Flow (end-to-end)

```
APScheduler (09:30 / 14:30 / 20:30 IST)
  → platform_ingest_job()
  → load ScraperConfig from UserProfile.scraper_config
  → scrape_all_platforms(config)
      ├── jobspy_adapter.scrape_jobspy(config)
      │     → jobspy.scrape_jobs(["linkedin","indeed","glassdoor"], ...)
      │     → _map_to_job_extract(row) × N
      │     → _persist_extracted(extracted, source=site)  [no LLM]
      │     → returns list[tuple[Job, bool]]
      └── naukri.scrape_naukri(config)
            → GET naukri.com/jobapi/v4/search?...
            → parse JSON → JobExtract × N
            → _persist_extracted(extracted, source="naukri")  [no LLM]
            → returns list[tuple[Job, bool]]
  → score_job(job, profile) for each new job
  → _score_and_notify_new_jobs() for jobs above threshold
  → send summary card to Telegram
```

---

## Migration Plan

1. Add `scraper_config` JSON column to `UserProfile` — `migrations/versions/002_scraper_config.py`
2. Move `claw/ingest/yc.py` → `claw/ingest/scrapers/yc.py`
3. Move `claw/ingest/gmail.py` → `claw/ingest/scrapers/gmail.py`
4. Add one-line re-exports at old paths during transition
5. Update `claw/scheduler/jobs.py` imports
6. Add `python-jobspy` to `pyproject.toml` dependencies
7. Add `platform_ingest_job` to scheduler
8. Add `/scrapers` command to handlers

---

## Invariants (preserved from existing system)

- All new scrapers call `_persist_extracted()` — same hard+soft de-dup applies
- `score_job()` is async — called outside session blocks
- `platform_ingest_job` runs with `max_instances=1` — no concurrent runs
- `UserProfile.scraper_config` is only written via `update_scraper_config()` in tracker service (never directly)

---

## Dependencies Added

| Package | Version | Purpose |
|---|---|---|
| `python-jobspy` | `>=0.1` | Unified LinkedIn/Indeed/Glassdoor scraper |

Playwright is installed automatically by JobSpy for browser-based platforms. First run requires `playwright install chromium`.

---

## Out of Scope

- Per-platform proxy rotation (can be added later via `ScraperConfig.proxy`)
- Filtering by salary range (JobSpy supports it, deferred)
- Naukri OAuth / logged-in scraping (public JSON API sufficient for now)
