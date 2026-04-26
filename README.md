# InternClaw

InternClaw is a Telegram-first internship copilot for finding roles, scoring them, generating application materials, and tracking follow-ups from one SQLite-backed workflow.

> Resume framing: InternClaw turns one base resume into role-specific bullets, a concise summary, and an outreach draft so each application starts from tailored materials instead of a blank page.

## What It Covers

- `/ingest <url>` and `/ingest_html <text>` for manual intake
- Automated job scraping: YC/HN, LinkedIn, Indeed, Glassdoor, Naukri (configurable)
- Gmail recruiter-label intake on a schedule
- Hybrid LLM + rules scoring with natural-language score explanations
- Scoring, shortlist, pack generation, apply tracking, and follow-up reminders
- LangSmith tracing for LLM call observability
- SQLite backups to `backups/YYYYMMDD.db`

## Setup

1. Create the conda environment.

```bash
conda create -n openclaw python=3.12 -y
conda activate openclaw
```

2. Install the package.

```bash
pip install -e .
```

3. If you want Gmail recruiter intake, install the optional extras too.

```bash
pip install -e ".[gmail]"
```

4. Create your local env file and fill in the required keys.

```bash
cp .env.example .env
```

Required values:

- `TELEGRAM_TOKEN`
- `TELEGRAM_ALLOWED_USER_ID`
- `ANTHROPIC_API_KEY`
- `OPENAI_API_KEY`

Optional for LangSmith tracing:

- `LANGSMITH_TRACING=true`
- `LANGSMITH_API_KEY`
- `LANGSMITH_PROJECT` (default: `intern-claw`)

5. Make sure `resume/master_resume.yaml` exists.

6. Upgrade the local DB if you want to apply migrations manually.

```bash
make migrate
```

The app also runs pending Alembic migrations automatically on startup, so an older
`claw.db` gets brought up to the current schema before the bot starts.

## Run

```bash
make run
```

Equivalent direct entrypoint:

```bash
python -m claw.main
```

Useful local commands:

```bash
conda run -n openclaw pytest tests -q
make migrate
```

## Telegram Flow

1. `/start` seeds the profile from `resume/master_resume.yaml`.
2. `/ingest <url>` or `/ingest_html <job text>` creates and scores a job.
3. `✓ Shortlist` moves the job to `shortlisted`.
4. `✉ Draft Pack` generates summary, bullets, and outreach.
5. `📝 Mark Applied` creates a `Submission` with follow-up tracking.
6. `/followups` and `/digest` surface due follow-ups.
7. `/list <filter>` shows jobs or submissions by stage/status.

## Scheduler

- Daily digest: `DIGEST_TIME` in `TIMEZONE`
- Follow-up scan: every 4 hours
- Job scrapers: `09:45`, `14:30`, `20:30` local time (YC, LinkedIn, Indeed, Glassdoor, Naukri — runs concurrently)
- Gmail scan: every 2 hours when `GMAIL_ENABLED=true`
- Backup: `02:00` local time

Toggle individual scrapers via `/scrapers set <key>=<value>` in Telegram (e.g. `yc_enabled=false`, `naukri_enabled=true`). Use `/scrapers` to see current config and `/scrapers run` to trigger a manual scrape.

## Gmail Setup

Authorize Gmail once before enabling scheduler-driven recruiter intake:

```bash
python -m claw.ingest.gmail auth
```

Then set these in `.env` as needed:

- `GMAIL_ENABLED=true`
- `GMAIL_CREDENTIALS_FILE=credentials.json`
- `GMAIL_TOKEN_FILE=token.json`
- `GMAIL_RECRUITER_LABEL=Recruiters`

## Demo Flow

The Week 3 portfolio/demo reel should capture this seven-step path:

1. `/start`
2. `/ingest <url>`
3. `✓ Shortlist`
4. `✉ Draft Pack`
5. `📝 Mark Applied`
6. `/followups`
7. `/list submitted`
