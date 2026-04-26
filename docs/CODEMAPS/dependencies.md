<!-- Generated: 2026-04-26 | Files scanned: 51 | Token estimate: ~700 -->

# Dependencies

## Runtime

| Package | Version | Purpose |
|---------|---------|---------|
| python-telegram-bot | >=22.0 | Telegram Bot API (polling mode) |
| litellm | >=1.50 | Unified LLM API (Anthropic + OpenAI) with provider-aware fallback |
| langsmith | >=0.3 | LLM tracing/observability (optional — no-op when disabled) |
| sqlalchemy | >=2.0 | Async ORM |
| aiosqlite | >=0.20 | Async SQLite driver |
| alembic | >=1.13 | DB migrations |
| pydantic | >=2.7 | Schemas + validation (SubmissionNoteEntry, ScraperConfig) |
| pydantic-settings | >=2.3 | Settings from .env + digest_time validator |
| httpx | >=0.27 | HTTP client (fetching job pages, YC scraping, platform scrapers) |
| trafilatura | >=1.9 | HTML → text extraction |
| readability-lxml | >=0.8 | Article extraction (content detection) |
| rapidfuzz | >=3.9 | Fuzzy string matching (skill overlap, job lookup) |
| apscheduler | >=3.10,<4 | Scheduled jobs (5: digest, follow-ups, scrapers, Gmail, backup) |
| structlog | >=24.1 | Structured logging |
| jinja2 | >=3.1 | Prompt templates (5 templates in claw/prompts/) |
| pyyaml | >=6.0 | Resume YAML parsing, profile YAML |
| python-dotenv | >=1.0 | .env loading |
| python-jobspy | >=0.1 | LinkedIn/Indeed/Glassdoor scraper adapter |
| beautifulsoup4 | >=4.12 | YC job page HTML parsing (fallback: regex) |
| lxml | >=5.0 | XML/HTML processing backend |
| google-api-python-client | (optional) | Gmail API client (if gmail_enabled=true) |
| google-auth-oauthlib | (optional) | Gmail OAuth 2.0 flow |

## Dev/Tooling

| Tool | Purpose |
|------|---------|
| pytest + pytest-asyncio | Testing (asyncio_mode=auto) |
| ruff | Formatter + linter (target py312) |
| mypy | Type checking (strict) |
| alembic | Schema migrations |

## External Services

| Service | Purpose | Auth | Added |
|---------|---------|------|-------|
| Telegram Bot API | User interaction | `TELEGRAM_TOKEN` | — |
| Anthropic API | Claude LLM (orchestrate) | `ANTHROPIC_API_KEY` | — |
| OpenAI API | GPT LLM (extract, summary, bullets, outreach) | `OPENAI_API_KEY` | — |
| LangSmith | LLM tracing/observability | `LANGSMITH_API_KEY` | — |
| YC/HN Jobs | Job posting scraper | (public, no auth) | Week 3 |
| LinkedIn/Indeed/Glassdoor | Job scraper via python-jobspy | (public, no auth) | Week 4 |
| Naukri | India job site scraper | (public, no auth) | Week 4 |
| Gmail API | Recruiter email scanner | OAuth 2.0 | Week 3 |
| Google Cloud | Gmail OAuth provider | `credentials.json`, `token.json` | Week 3 |

## Prompt Templates

`claw/prompts/` — Jinja2 templates rendered before LLM calls:

| Template | Variables |
|----------|-----------|
| `role_summary.jinja` | company, title, location, description, skills |
| `resume_bullets.jinja` | company, title, job_skills, description, experience, projects |
| `outreach_cold.jinja` | company, title, description, name, summary, skills, top_achievement |
| `outreach_followup.jinja` | company, title, name, days_since |
| `outreach_thankyou.jinja` | company, title, name |

## ScraperConfig Fields

| Field | Type | Default | Purpose |
|-------|------|---------|---------|
| `query` | str | built from profile roles + defaults | Search query for all scrapers |
| `location` | str | first preferred_location or "India" | Location filter for all scrapers |
| `results_per_site` | int | 20 | Max accepted results per site (after qualification) |
| `yc_batch_size` | int | 20 (from settings) | Max jobs per YC scan |
| `yc_enabled` | bool | True (from settings) | Enable YC/HN scraping |
| `score_threshold` | float | 40.0 | Minimum score to accept/notify |
| `jobspy_hours_old` | int \| None | 24 (from settings) | Filter jobspy results by freshness |
| `jobspy_max_pages` | int | 10 (from settings) | Max pagination pages for jobspy |
| `country_indeed` | str \| None | auto-detected | Indeed country code (auto from location) |
| `linkedin_enabled` | bool | True | Enable LinkedIn |
| `indeed_enabled` | bool | True | Enable Indeed |
| `glassdoor_enabled` | bool | True | Enable Glassdoor |
| `naukri_enabled` | bool | True | Enable Naukri |

## Config Settings

| Setting | Type | Default | Purpose |
|---------|------|---------|---------|
| `yc_ingest_enabled` | bool | True | Enable YC/HN scraping |
| `yc_batch_size` | int | 20 | Max jobs to fetch per YC scan |
| `yc_score_notify_threshold` | float | 40.0 | Minimum score to notify user |
| `platform_ingest_enabled` | bool | True | Master switch for all job scrapers |
| `platform_score_notify_threshold` | float | 40.0 | Minimum score to notify for scraper jobs |
| `platform_jobspy_hours_old` | int | 24 | Filter jobspy by posting freshness |
| `platform_jobspy_max_pages` | int | 10 | Max pagination depth for jobspy |
| `gmail_enabled` | bool | False | Enable Gmail recruiter scanning |
| `gmail_credentials_file` | str | credentials.json | Google OAuth credentials path |
| `gmail_token_file` | str | token.json | Google OAuth token cache |
| `gmail_recruiter_label` | str | Recruiters | Gmail label to scan |
| `backup_dir` | str | backups | Database backup directory |
| `backup_keep_days` | int | 7 | Retention window for backups |
| `digest_time` | str | 09:00 | Daily digest time (HH:MM 24-hour format with validator) |
| `langsmith_tracing` | bool | False | Enable LangSmith LLM tracing |
| `langsmith_api_key` | str | "" | LangSmith API key |
| `langsmith_project` | str | internship-claw | LangSmith project name |
| `langsmith_endpoint` | str | "" | Custom LangSmith endpoint |
