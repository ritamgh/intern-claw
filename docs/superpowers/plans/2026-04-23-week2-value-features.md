# Week 2 — Value Features Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the full "pack" flow — generate summary, tailored resume bullets, and cold outreach for a job, then let the user mark it applied with a follow-up scheduled, plus a daily digest and follow-up scanner via APScheduler.

**Architecture:** Generation functions (summary/resume/outreach) render Jinja2 prompt templates, call LiteLLM via the existing `complete()` wrapper, and return typed results. New Telegram commands (`/pack`, `/apply`, `/digest`, `/followups`) wire these generators through approval-gated `PendingAction` rows. APScheduler runs two jobs: a daily digest at 09:00 IST and a follow-up scanner every 4 h — both share the existing `get_session` factory.

**Tech Stack:** Jinja2 (templates), python-telegram-bot v22+ (new command handlers + callback actions), APScheduler 4 AsyncIOScheduler + AsyncIOExecutor, existing `claw.llm.complete`, SQLAlchemy async sessions, pytest-asyncio.

---

## File Map

| File | Action | Responsibility |
|------|--------|----------------|
| `claw/schemas.py` | Modify | Add `Education`, `Experience`, `Project`, `ResumeData`, `BulletList`, `GeneratedPack` |
| `claw/prompts/role_summary.jinja` | Create | System prompt for role summary card |
| `claw/prompts/resume_bullets.jinja` | Create | System prompt for tailored resume bullets |
| `claw/prompts/outreach_cold.jinja` | Create | System prompt for cold outreach |
| `claw/prompts/outreach_followup.jinja` | Create | System prompt for follow-up email |
| `claw/prompts/outreach_thankyou.jinja` | Create | System prompt for thank-you email |
| `claw/generation/resume.py` | Create | `load_resume()` YAML→ResumeData, `generate_bullets()` |
| `claw/generation/summary.py` | Create | `generate_summary()` role card |
| `claw/generation/outreach.py` | Create | `generate_outreach(kind, ...)` three variants |
| `claw/notify/formatting.py` | Modify | Add `pack_card()`, `digest_card()`, `followup_reminder_card()` |
| `claw/notify/handlers.py` | Modify | Add `pack_command`, `apply_command`, `digest_command`, `followups_command` |
| `claw/notify/callbacks.py` | Modify | Replace `pack` stub; add `apply_confirm` action |
| `claw/notify/telegram_app.py` | Modify | Wire four new commands |
| `claw/scheduler/jobs.py` | Create | `build_scheduler(app)` with digest + follow-up scan |
| `claw/main.py` | Modify | Start/stop APScheduler alongside Telegram app |
| `tests/test_pending_actions.py` | Create | PendingAction lifecycle unit tests |
| `tests/test_prompts_render.py` | Create | Jinja2 template render tests |
| `tests/test_telegram_flow.py` | Create | Handler unit tests (mocked Telegram + LLM) |

---

## Task 1 — Extend schemas with resume types

**Files:**
- Modify: `claw/schemas.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_prompts_render.py (start of file — just the import test for now)
from claw.schemas import ResumeData, Education, Experience, Project, BulletList, GeneratedPack

def test_resume_data_round_trips():
    rd = ResumeData(
        name="Ritam",
        summary="AI student",
        education=[Education(institution="SRM", degree="B.Tech", field="AI", period="2023-2027", gpa="8.83")],
        experience=[Experience(company="Acme", role="Intern", period="2025", bullets=["Built X"])],
        projects=[Project(name="DeanBot", tags=["RAG"], bullets=["Used FAISS"])],
        skills=["Python", "PyTorch"],
    )
    assert rd.name == "Ritam"
    assert rd.experience[0].company == "Acme"

def test_generated_pack_fields():
    gp = GeneratedPack(summary="Nice role", bullets=["• Built X", "• Led Y"], outreach="Hi there")
    assert len(gp.bullets) == 2
```

- [ ] **Step 2: Run test to verify it fails**

```
cd /Users/atom/Developer/Projects/internship-claw
conda run -n openclaw pytest tests/test_prompts_render.py::test_resume_data_round_trips -v
```
Expected: `ImportError` — `ResumeData` not defined yet.

- [ ] **Step 3: Add schemas to `claw/schemas.py`**

Append after the existing `ProfileData` class:

```python
class Education(BaseModel):
    institution: str
    degree: str
    field: str
    period: str
    gpa: str = ""


class Experience(BaseModel):
    company: str
    role: str
    period: str
    bullets: list[str] = []


class Project(BaseModel):
    name: str
    tags: list[str] = []
    bullets: list[str] = []


class ResumeData(BaseModel):
    name: str
    summary: str = ""
    email: str = ""
    github: str = ""
    linkedin: str = ""
    education: list[Education] = []
    experience: list[Experience] = []
    projects: list[Project] = []
    skills: list[str] = []  # flat list of all skill strings


class BulletList(BaseModel):
    bullets: list[str]


class GeneratedPack(BaseModel):
    summary: str
    bullets: list[str]
    outreach: str
```

- [ ] **Step 4: Run tests to verify they pass**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_resume_data_round_trips tests/test_prompts_render.py::test_generated_pack_fields -v
```
Expected: `2 passed`.

- [ ] **Step 5: Commit**

```bash
git add claw/schemas.py tests/test_prompts_render.py
git commit -m "feat: add resume and generation schemas (ResumeData, BulletList, GeneratedPack)"
```

---

## Task 2 — Jinja2 prompt templates

**Files:**
- Create: `claw/prompts/role_summary.jinja`
- Create: `claw/prompts/resume_bullets.jinja`
- Create: `claw/prompts/outreach_cold.jinja`
- Create: `claw/prompts/outreach_followup.jinja`
- Create: `claw/prompts/outreach_thankyou.jinja`

- [ ] **Step 1: Create `claw/prompts/role_summary.jinja`**

```jinja2
You are a concise internship advisor. Write a 3-4 sentence role summary card for a candidate reviewing whether to apply to this role. Cover: what the company does, what the intern would work on, and one concrete reason why this role fits this candidate's background. Be specific and honest — no fluff.

## Job Posting
Company: {{ company }}
Title: {{ title }}
Location: {{ location }}
Description:
{{ description[:2000] }}

## Candidate Skills
{{ skills | join(', ') }}
```

- [ ] **Step 2: Create `claw/prompts/resume_bullets.jinja`**

```jinja2
You are a resume expert. Write exactly 4 tailored bullet points for a candidate applying to the role below. Each bullet must: start with a strong past-tense action verb, reference a specific project or experience from the candidate's background, and include quantified impact where the original bullet has numbers. Tailor each bullet to the required skills of the target role. Return JSON: {"bullets": ["...", "...", "...", "..."]}

## Target Role
Company: {{ company }}
Title: {{ title }}
Required skills: {{ job_skills | join(', ') }}
Description excerpt: {{ description[:800] }}

## Candidate Experience
{% for exp in experience %}
### {{ exp.company }} — {{ exp.role }} ({{ exp.period }})
{% for b in exp.bullets %}
- {{ b }}
{% endfor %}
{% endfor %}

{% for proj in projects %}
### Project: {{ proj.name }} [{{ proj.tags | join(', ') }}]
{% for b in proj.bullets %}
- {{ b }}
{% endfor %}
{% endfor %}
```

- [ ] **Step 3: Create `claw/prompts/outreach_cold.jinja`**

```jinja2
Write a cold outreach message (email or LinkedIn DM) from a student applying for an internship. Max 150 words. Structure: 1 sentence on why you're specifically interested in this company (not generic), 1-2 sentences on your most relevant achievement with a number, 1 sentence clear ask (coffee chat or applying directly). No subject line. Sign off with the candidate's name.

## Target Role
Company: {{ company }}
Title: {{ title }}
About the company: {{ description[:500] }}

## Candidate
Name: {{ name }}
Background: {{ summary }}
Top skills: {{ skills | join(', ') }}
Strongest recent achievement: {{ top_achievement }}
```

- [ ] **Step 4: Create `claw/prompts/outreach_followup.jinja`**

```jinja2
Write a brief follow-up email (max 80 words) from a candidate who applied {{ days_since }} days ago and hasn't heard back. Polite, direct, adds one new piece of value (a relevant recent achievement or news about the company). Sign off with the candidate's name. No subject line.

## Context
Company: {{ company }}
Role: {{ title }}
Candidate name: {{ name }}
```

- [ ] **Step 5: Create `claw/prompts/outreach_thankyou.jinja`**

```jinja2
Write a brief thank-you note (max 80 words) from a candidate after an interview. Grateful, specific (mention one topic from the interview), reinforces fit in one sentence. Sign off with the candidate's name. No subject line.

## Context
Company: {{ company }}
Role: {{ title }}
Candidate name: {{ name }}
```

- [ ] **Step 6: Write template render test**

Add to `tests/test_prompts_render.py`:

```python
import os
from jinja2 import Environment, FileSystemLoader

PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "claw", "prompts")

def _env() -> Environment:
    return Environment(loader=FileSystemLoader(PROMPTS_DIR))

def test_role_summary_renders():
    tmpl = _env().get_template("role_summary.jinja")
    out = tmpl.render(company="Acme", title="ML Intern", location="Remote",
                      description="We build AI tools.", skills=["Python", "PyTorch"])
    assert "Acme" in out
    assert "ML Intern" in out

def test_resume_bullets_renders():
    tmpl = _env().get_template("resume_bullets.jinja")
    out = tmpl.render(
        company="Acme", title="ML Intern", job_skills=["Python"],
        description="Build models.",
        experience=[{"company": "X", "role": "Intern", "period": "2025", "bullets": ["Did Y"]}],
        projects=[{"name": "Z", "tags": ["AI"], "bullets": ["Built W"]}],
    )
    assert "Acme" in out

def test_outreach_cold_renders():
    tmpl = _env().get_template("outreach_cold.jinja")
    out = tmpl.render(company="Acme", title="ML Intern", description="AI startup.",
                      name="Ritam", summary="AI student", skills=["Python"],
                      top_achievement="Built X with 97% accuracy")
    assert "Ritam" in out

def test_outreach_followup_renders():
    tmpl = _env().get_template("outreach_followup.jinja")
    out = tmpl.render(company="Acme", title="ML Intern", name="Ritam", days_since=7)
    assert "Ritam" in out

def test_outreach_thankyou_renders():
    tmpl = _env().get_template("outreach_thankyou.jinja")
    out = tmpl.render(company="Acme", title="ML Intern", name="Ritam")
    assert "Ritam" in out
```

- [ ] **Step 7: Run template tests**

```
conda run -n openclaw pytest tests/test_prompts_render.py -v
```
Expected: `7 passed`.

- [ ] **Step 8: Commit**

```bash
git add claw/prompts/ tests/test_prompts_render.py
git commit -m "feat: add jinja2 prompt templates for summary, bullets, outreach variants"
```

---

## Task 3 — `claw/generation/resume.py`

**Files:**
- Create: `claw/generation/resume.py`
- Modify: `claw/generation/__init__.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_prompts_render.py`:

```python
import pytest
from unittest.mock import AsyncMock, patch
from claw.generation.resume import load_resume, generate_bullets
from claw.schemas import BulletList

def test_load_resume_reads_yaml():
    resume = load_resume("resume/master_resume.yaml")
    assert resume.name == "Ritam Ghosh"
    assert len(resume.experience) > 0
    assert len(resume.projects) > 0
    assert "Python" in resume.skills

@pytest.mark.asyncio
async def test_generate_bullets_calls_llm():
    from types import SimpleNamespace
    job = SimpleNamespace(
        company="Acme", title="ML Intern", description="Build models.",
        extracted_skills=["Python", "PyTorch"],
    )
    resume = load_resume("resume/master_resume.yaml")
    fake_result = BulletList(bullets=["• Built X", "• Led Y", "• Improved Z", "• Shipped W"])
    with patch("claw.generation.resume.complete", new_callable=AsyncMock, return_value=fake_result):
        result = await generate_bullets(job, resume)
    assert len(result) == 4
    assert all(isinstance(b, str) for b in result)
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_load_resume_reads_yaml -v
```
Expected: `ModuleNotFoundError` for `claw.generation.resume`.

- [ ] **Step 3: Create `claw/generation/resume.py`**

```python
import os
from typing import TYPE_CHECKING

import yaml
from jinja2 import Environment, FileSystemLoader

from claw.llm import complete
from claw.schemas import BulletList, Education, Experience, Project, ResumeData

_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(_PROMPTS_DIR))


def load_resume(path: str = "resume/master_resume.yaml") -> ResumeData:
    with open(path) as f:
        raw = yaml.safe_load(f)

    education = [
        Education(
            institution=e.get("institution", ""),
            degree=e.get("degree", ""),
            field=e.get("field", ""),
            period=e.get("period", ""),
            gpa=str(e.get("gpa", "")),
        )
        for e in (raw.get("education") or [])
    ]

    experience = [
        Experience(
            company=e.get("company", ""),
            role=e.get("role", ""),
            period=e.get("period", ""),
            bullets=e.get("bullets", []),
        )
        for e in (raw.get("experience") or [])
    ]

    projects = [
        Project(
            name=p.get("name", ""),
            tags=p.get("tags", []),
            bullets=p.get("bullets", []),
        )
        for p in (raw.get("projects") or [])
    ]

    skills_raw = raw.get("skills", {})
    flat_skills: list[str] = []
    if isinstance(skills_raw, dict):
        for v in skills_raw.values():
            if isinstance(v, list):
                flat_skills.extend(v)
    elif isinstance(skills_raw, list):
        flat_skills = skills_raw

    return ResumeData(
        name=raw.get("name", ""),
        summary=raw.get("summary", ""),
        email=raw.get("email", ""),
        github=raw.get("github", ""),
        linkedin=raw.get("linkedin", ""),
        education=education,
        experience=experience,
        projects=projects,
        skills=flat_skills,
    )


async def generate_bullets(job, resume: ResumeData) -> list[str]:
    env = _jinja_env()
    system_prompt = env.get_template("resume_bullets.jinja").render(
        company=job.company,
        title=job.title,
        job_skills=getattr(job, "extracted_skills", []),
        description=getattr(job, "description", ""),
        experience=[e.model_dump() for e in resume.experience],
        projects=[p.model_dump() for p in resume.projects],
    )
    result: BulletList = await complete(
        "bullets",
        messages=[{"role": "user", "content": system_prompt}],
        schema=BulletList,
    )
    return result.bullets
```

- [ ] **Step 4: Update `claw/generation/__init__.py`**

```python
from claw.generation.resume import generate_bullets, load_resume
from claw.generation.summary import generate_summary
from claw.generation.outreach import generate_outreach

__all__ = ["generate_summary", "generate_bullets", "generate_outreach", "load_resume"]
```

Note: `summary.py` and `outreach.py` don't exist yet — update `__init__.py` after Task 4 and 5.

- [ ] **Step 5: Run tests to verify they pass**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_load_resume_reads_yaml tests/test_prompts_render.py::test_generate_bullets_calls_llm -v
```
Expected: `2 passed`.

- [ ] **Step 6: Commit**

```bash
git add claw/generation/resume.py tests/test_prompts_render.py
git commit -m "feat: add resume loader and bullet generator"
```

---

## Task 4 — `claw/generation/summary.py`

**Files:**
- Create: `claw/generation/summary.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_prompts_render.py`:

```python
@pytest.mark.asyncio
async def test_generate_summary_calls_llm():
    from types import SimpleNamespace
    from claw.generation.summary import generate_summary
    job = SimpleNamespace(
        company="Acme", title="ML Intern", location="Remote",
        description="We build AI tools for enterprises.",
    )
    profile = SimpleNamespace(skill_keywords=["Python", "PyTorch"])
    with patch("claw.generation.summary.complete", new_callable=AsyncMock, return_value="Great role at Acme."):
        result = await generate_summary(job, profile)
    assert "Acme" in result or len(result) > 0
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_generate_summary_calls_llm -v
```
Expected: `ModuleNotFoundError`.

- [ ] **Step 3: Create `claw/generation/summary.py`**

```python
import os

from jinja2 import Environment, FileSystemLoader

from claw.llm import complete

_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(_PROMPTS_DIR))


async def generate_summary(job, profile) -> str:
    env = _jinja_env()
    prompt = env.get_template("role_summary.jinja").render(
        company=job.company,
        title=job.title,
        location=getattr(job, "location", ""),
        description=getattr(job, "description", ""),
        skills=getattr(profile, "skill_keywords", []),
    )
    return await complete(
        "summary",
        messages=[{"role": "user", "content": prompt}],
    )
```

- [ ] **Step 4: Run test to verify it passes**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_generate_summary_calls_llm -v
```
Expected: `1 passed`.

- [ ] **Step 5: Commit**

```bash
git add claw/generation/summary.py tests/test_prompts_render.py
git commit -m "feat: add role summary generator"
```

---

## Task 5 — `claw/generation/outreach.py`

**Files:**
- Create: `claw/generation/outreach.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_prompts_render.py`:

```python
@pytest.mark.asyncio
async def test_generate_outreach_cold():
    from claw.generation.outreach import generate_outreach
    from claw.schemas import ResumeData, Experience
    resume = ResumeData(name="Ritam", summary="AI student", skills=["Python"],
                        experience=[Experience(company="Acme", role="Intern", period="2025",
                                               bullets=["Built X with 97% accuracy"])])
    job = SimpleNamespace(company="Startup", title="ML Intern",
                          description="We build agents.", location="Remote")
    with patch("claw.generation.outreach.complete", new_callable=AsyncMock, return_value="Hi there..."):
        result = await generate_outreach("cold", job, resume)
    assert isinstance(result, str)
    assert len(result) > 0

@pytest.mark.asyncio
async def test_generate_outreach_followup():
    from claw.generation.outreach import generate_outreach
    from claw.schemas import ResumeData
    resume = ResumeData(name="Ritam", summary="AI student")
    job = SimpleNamespace(company="Startup", title="ML Intern",
                          description="", location="Remote")
    with patch("claw.generation.outreach.complete", new_callable=AsyncMock, return_value="Following up..."):
        result = await generate_outreach("followup", job, resume, days_since=7)
    assert isinstance(result, str)
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_generate_outreach_cold -v
```
Expected: `ModuleNotFoundError`.

- [ ] **Step 3: Create `claw/generation/outreach.py`**

```python
import os
from typing import Literal

from jinja2 import Environment, FileSystemLoader

from claw.llm import complete
from claw.schemas import ResumeData

_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")

OutreachKind = Literal["cold", "followup", "thankyou"]


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(_PROMPTS_DIR))


def _top_achievement(resume: ResumeData) -> str:
    for exp in resume.experience:
        for b in exp.bullets:
            if any(char.isdigit() for char in b):
                return b
    for exp in resume.experience:
        if exp.bullets:
            return exp.bullets[0]
    return resume.summary or ""


async def generate_outreach(
    kind: OutreachKind,
    job,
    resume: ResumeData,
    *,
    days_since: int = 7,
) -> str:
    env = _jinja_env()
    template_map: dict[OutreachKind, str] = {
        "cold": "outreach_cold.jinja",
        "followup": "outreach_followup.jinja",
        "thankyou": "outreach_thankyou.jinja",
    }
    tmpl = env.get_template(template_map[kind])

    if kind == "cold":
        prompt = tmpl.render(
            company=job.company,
            title=job.title,
            description=getattr(job, "description", ""),
            name=resume.name,
            summary=resume.summary,
            skills=resume.skills[:8],
            top_achievement=_top_achievement(resume),
        )
    elif kind == "followup":
        prompt = tmpl.render(
            company=job.company,
            title=job.title,
            name=resume.name,
            days_since=days_since,
        )
    else:  # thankyou
        prompt = tmpl.render(
            company=job.company,
            title=job.title,
            name=resume.name,
        )

    return await complete("outreach", messages=[{"role": "user", "content": prompt}])
```

- [ ] **Step 4: Update `claw/generation/__init__.py`**

```python
from claw.generation.outreach import generate_outreach
from claw.generation.resume import generate_bullets, load_resume
from claw.generation.summary import generate_summary

__all__ = ["generate_summary", "generate_bullets", "generate_outreach", "load_resume"]
```

- [ ] **Step 5: Run all generation tests**

```
conda run -n openclaw pytest tests/test_prompts_render.py -v
```
Expected: all tests pass (at minimum: `test_load_resume_reads_yaml`, `test_generate_bullets_calls_llm`, `test_generate_summary_calls_llm`, `test_generate_outreach_cold`, `test_generate_outreach_followup`, and all template render tests).

- [ ] **Step 6: Commit**

```bash
git add claw/generation/ tests/test_prompts_render.py
git commit -m "feat: add outreach generator and wire generation __init__"
```

---

## Task 6 — Update formatting.py with pack/digest/followup cards

**Files:**
- Modify: `claw/notify/formatting.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_prompts_render.py`:

```python
def test_pack_card_formats():
    from types import SimpleNamespace
    from claw.notify.formatting import pack_card
    job = SimpleNamespace(id="abc123", company="Acme", title="ML Intern",
                          location="Remote", link="https://example.com")
    pack = SimpleNamespace(
        summary="Great role at Acme.",
        bullets=["• Built X", "• Led Y", "• Improved Z", "• Shipped W"],
        outreach="Hi, I'm interested...",
    )
    card = pack_card(job, pack)
    assert "Acme" in card
    assert "Built X" in card
    assert "Hi, I'm interested" in card

def test_digest_card_formats():
    from types import SimpleNamespace
    from claw.notify.formatting import digest_card
    jobs = [
        SimpleNamespace(id=f"id{i}", company=f"Co{i}", title="Intern",
                        location="Remote", link=f"https://example.com/{i}",
                        score=SimpleNamespace(total=80-i*5))
        for i in range(3)
    ]
    card = digest_card(jobs, followup_count=2)
    assert "Co0" in card
    assert "2" in card  # followup count
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_pack_card_formats -v
```
Expected: `ImportError` — `pack_card` not defined.

- [ ] **Step 3: Add `pack_card`, `digest_card`, `followup_reminder_card` to `claw/notify/formatting.py`**

Append to the file:

```python
def pack_card(job, pack) -> str:
    bullets_md = "\n".join(f"• {_escape(b.lstrip('•').strip())}" for b in pack.bullets)
    return (
        f"*Pack ready: {_escape(job.company)} — {_escape(job.title)}*\n\n"
        f"*Summary*\n{_escape(pack.summary)}\n\n"
        f"*Tailored bullets*\n{bullets_md}\n\n"
        f"*Cold outreach draft*\n{_escape(pack.outreach)}"
    )


def digest_card(shortlisted_jobs: list, *, followup_count: int) -> str:
    if not shortlisted_jobs:
        top_lines = "_No new shortlisted roles today\\._"
    else:
        job_lines = []
        for j in shortlisted_jobs[:3]:
            score_str = f"{j.score.total:.0f}" if hasattr(j, "score") and j.score else "—"
            job_lines.append(
                f"  • *{_escape(j.company)}* — {_escape(j.title)}  ⭐{_escape(score_str)}"
            )
        top_lines = "\n".join(job_lines)

    followup_line = (
        f"📬 *{followup_count} follow\\-up{'s' if followup_count != 1 else ''} due today*"
        if followup_count > 0
        else ""
    )
    return (
        "*🌅 Daily Digest*\n\n"
        f"*Top shortlisted roles:*\n{top_lines}"
        + (f"\n\n{followup_line}" if followup_line else "")
    )


def followup_reminder_card(job, sub) -> str:
    due = sub.follow_up_due.strftime("%b %d") if sub.follow_up_due else "today"
    status = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
    return (
        f"📬 *Follow\\-up due: {_escape(due)}*\n"
        f"*{_escape(job.company)}* — {_escape(job.title)}\n"
        f"Status: `{_escape(status)}`\n"
        f"🔗 [Link]({job.link})"
    )
```

- [ ] **Step 4: Run tests to verify they pass**

```
conda run -n openclaw pytest tests/test_prompts_render.py::test_pack_card_formats tests/test_prompts_render.py::test_digest_card_formats -v
```
Expected: `2 passed`.

- [ ] **Step 5: Commit**

```bash
git add claw/notify/formatting.py tests/test_prompts_render.py
git commit -m "feat: add pack_card, digest_card, followup_reminder_card formatters"
```

---

## Task 7 — `/pack` command + callback

**Files:**
- Modify: `claw/notify/handlers.py`
- Modify: `claw/notify/callbacks.py`
- Modify: `claw/notify/telegram_app.py`

- [ ] **Step 1: Write the failing test**

Create `tests/test_telegram_flow.py`:

```python
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def _make_update(text="/pack abc123", user_id=12345):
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


@pytest.mark.asyncio
async def test_pack_command_missing_arg():
    from claw.notify.handlers import pack_command
    update = _make_update()
    context = _make_context(args=[])
    with patch("claw.config.settings") as mock_settings:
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

    with patch("claw.config.settings") as mock_settings, \
         patch("claw.notify.handlers.get_session") as mock_gs:
        mock_settings.telegram_allowed_user_id = 12345
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        mock_session.scalar = AsyncMock(return_value=None)  # no profile
        mock_gs.return_value = mock_session
        await pack_command(update, context)

    sent_msg.edit_text.assert_called_once()
    assert "profile" in sent_msg.edit_text.call_args[0][0].lower()
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_telegram_flow.py::test_pack_command_missing_arg -v
```
Expected: `ImportError` — `pack_command` not in handlers.

- [ ] **Step 3: Add `pack_command` to `claw/notify/handlers.py`**

Add imports at the top of the existing imports block:

```python
from claw.generation.resume import generate_bullets, load_resume
from claw.generation.summary import generate_summary
from claw.generation.outreach import generate_outreach
from claw.notify.formatting import pack_card
from claw.schemas import GeneratedPack
```

Add the function (before the last line / after existing handlers):

```python
async def pack_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /pack <job_id>")
        return

    job_id = context.args[0]
    msg = await update.message.reply_text("⏳ Generating pack…")

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        job = await session.get(Job, job_id)

    if profile is None:
        await msg.edit_text("No profile found. Run /start first.")
        return
    if job is None:
        await msg.edit_text(f"Job {job_id[:8]}… not found.")
        return

    try:
        resume = load_resume(profile.resume_path)
        summary_text, bullets, outreach_text = await asyncio.gather(
            generate_summary(job, profile),
            generate_bullets(job, resume),
            generate_outreach("cold", job, resume),
        )
    except Exception as exc:
        logger.exception("Pack generation failed for job_id=%s", job_id)
        await msg.edit_text(f"❌ Pack generation failed: {exc}")
        return

    pack = GeneratedPack(summary=summary_text, bullets=bullets, outreach=outreach_text)

    # Persist bullets in workflow notes for apply-time snapshot
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        if wf:
            import json
            wf.stage = JobStage.materials_ready
            wf.materials_ready_at = datetime.utcnow()
            wf.notes = json.dumps(bullets)

    card = pack_card(job, pack)
    apply_keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("📝 Mark Applied", callback_data=f"apply:{job_id}"),
        InlineKeyboardButton("⏰ Snooze 3d", callback_data=f"snooze:{job_id}"),
    ]])
    await msg.edit_text(card, parse_mode="MarkdownV2", reply_markup=apply_keyboard)
    await log_event("pack_generated", job_id=job_id)
```

Also add `import asyncio` at the top of handlers.py if not present.

- [ ] **Step 4: Fix the `pack` stub in `claw/notify/callbacks.py`**

Replace the stub line:

```python
# OLD (stub):
elif action == "pack":
    await query.edit_message_text("⏳ Generating pack… (use /pack <job_id> for now)")
```

With:

```python
elif action == "pack":
    # Delegate to the pack_command flow via a direct handler call
    from claw.notify.handlers import pack_command
    from telegram.ext import ContextTypes
    # Reconstruct a minimal context with args=[job_id]
    pseudo_ctx = ContextTypes.DEFAULT_TYPE.__new__(ContextTypes.DEFAULT_TYPE)  # type: ignore[misc]
    pseudo_ctx.__dict__["args"] = [payload]
    # Edit the original message to "generating" first
    await query.edit_message_text("⏳ Generating pack…")
    # We can't reuse pack_command directly (it calls reply_text, not edit_message_text).
    # Instead, inline the generation logic here.
    from claw.db import get_session
    from claw.generation.resume import generate_bullets, load_resume
    from claw.generation.summary import generate_summary
    from claw.generation.outreach import generate_outreach
    from claw.notify.formatting import pack_card
    from claw.schemas import GeneratedPack
    from claw.models import JobStage, JobWorkflow, Job, UserProfile
    from claw.tracker.service import log_event
    from sqlalchemy import select
    import asyncio, json
    from datetime import datetime

    async with get_session() as session:
        profile = await session.scalar(select(UserProfile).limit(1))
        job = await session.get(Job, payload)

    if profile is None:
        await query.edit_message_text("No profile. Run /start first.")
        return
    if job is None:
        await query.edit_message_text(f"Job not found: {payload[:8]}…")
        return

    try:
        resume = load_resume(profile.resume_path)
        summary_text, bullets, outreach_text = await asyncio.gather(
            generate_summary(job, profile),
            generate_bullets(job, resume),
            generate_outreach("cold", job, resume),
        )
    except Exception as exc:
        await query.edit_message_text(f"❌ Pack generation failed: {exc}")
        return

    pack = GeneratedPack(summary=summary_text, bullets=bullets, outreach=outreach_text)

    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == payload))
        if wf:
            wf.stage = JobStage.materials_ready
            wf.materials_ready_at = datetime.utcnow()
            wf.notes = json.dumps(bullets)

    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    apply_keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("📝 Mark Applied", callback_data=f"apply:{payload}"),
        InlineKeyboardButton("⏰ Snooze 3d", callback_data=f"snooze:{payload}"),
    ]])
    card = pack_card(job, pack)
    await query.edit_message_text(card, parse_mode="MarkdownV2", reply_markup=apply_keyboard)
    await log_event("pack_generated", job_id=payload)
```

- [ ] **Step 5: Wire `/pack` in `claw/notify/telegram_app.py`**

Add import:
```python
from claw.notify.handlers import pack_command
```

Add handler registration:
```python
app.add_handler(CommandHandler("pack", pack_command))
```

- [ ] **Step 6: Run tests**

```
conda run -n openclaw pytest tests/test_telegram_flow.py -v
```
Expected: `test_pack_command_missing_arg` and `test_pack_command_no_profile` pass.

- [ ] **Step 7: Commit**

```bash
git add claw/notify/handlers.py claw/notify/callbacks.py claw/notify/telegram_app.py tests/test_telegram_flow.py
git commit -m "feat: implement /pack command and fix pack callback stub"
```

---

## Task 8 — `/apply` command (approval-gated)

**Files:**
- Modify: `claw/notify/handlers.py`
- Modify: `claw/notify/callbacks.py`
- Modify: `claw/notify/telegram_app.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_telegram_flow.py`:

```python
@pytest.mark.asyncio
async def test_apply_command_missing_arg():
    from claw.notify.handlers import apply_command
    update = _make_update()
    context = _make_context(args=[])
    with patch("claw.config.settings") as mock_settings:
        mock_settings.telegram_allowed_user_id = 12345
        await apply_command(update, context)
    update.message.reply_text.assert_called_once()
    assert "Usage" in update.message.reply_text.call_args[0][0]
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_telegram_flow.py::test_apply_command_missing_arg -v
```
Expected: `ImportError` — `apply_command` not in handlers.

- [ ] **Step 3: Add `apply_command` to `claw/notify/handlers.py`**

```python
async def apply_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /apply <job_id>")
        return

    job_id = context.args[0]

    async with get_session() as session:
        job = await session.get(Job, job_id)

    if job is None:
        await update.message.reply_text(f"Job {job_id[:8]}… not found.")
        return

    action = await create_pending_action(
        ActionType.mark_applied,
        {"job_id": job_id},
    )
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✓ Confirm apply", callback_data=f"apply_confirm:{action.id}"),
        InlineKeyboardButton("✗ Cancel", callback_data=f"cancel:{action.id}"),
    ]])
    from claw.notify.formatting import _escape
    await update.message.reply_text(
        f"📝 Mark *{_escape(job.company)} — {_escape(job.title)}* as applied?",
        parse_mode="MarkdownV2",
        reply_markup=keyboard,
    )
```

- [ ] **Step 4: Update `apply` callback in `claw/notify/callbacks.py` to be approval-gated**

Replace the current direct `create_submission` call:

```python
# OLD (no approval gate):
elif action == "apply":
    await create_submission(payload, follow_up_days=settings.follow_up_days)
    await query.edit_message_text(f"📝 Marked as applied! Follow-up scheduled in {settings.follow_up_days}d.")
```

With:

```python
elif action == "apply":
    # Show confirmation gate — payload is job_id
    from claw.models import Job
    from claw.tracker.service import create_pending_action
    from claw.models import ActionType
    async with get_session() as session:
        job = await session.get(Job, payload)
    if job is None:
        await query.edit_message_text(f"Job not found: {payload[:8]}…")
        return
    pending = await create_pending_action(ActionType.mark_applied, {"job_id": payload})
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✓ Confirm apply", callback_data=f"apply_confirm:{pending.id}"),
        InlineKeyboardButton("✗ Cancel", callback_data=f"cancel:{pending.id}"),
    ]])
    from claw.notify.formatting import _escape
    await query.edit_message_text(
        f"📝 Mark *{_escape(job.company)} — {_escape(job.title)}* as applied?",
        parse_mode="MarkdownV2",
        reply_markup=keyboard,
    )
```

- [ ] **Step 5: Add `apply_confirm` handler in `claw/notify/callbacks.py`**

Add this elif branch in `dispatch_callback`, after the `cancel` branch:

```python
elif action == "apply_confirm":
    result = await resolve_pending_action(payload, outcome="confirmed")
    if result is None:
        await query.edit_message_text("❌ Action expired. Re-tap Mark Applied.")
        return
    job_id = result.payload.get("job_id", "")
    # Grab bullets snapshot from JobWorkflow.notes
    from claw.models import JobWorkflow, Job
    from sqlalchemy import select
    import json
    async with get_session() as session:
        wf = await session.scalar(select(JobWorkflow).where(JobWorkflow.job_id == job_id))
        job = await session.get(Job, job_id)
    bullets_snapshot = []
    if wf and wf.notes:
        try:
            bullets_snapshot = json.loads(wf.notes)
        except json.JSONDecodeError:
            pass
    sub = await create_submission(job_id, follow_up_days=settings.follow_up_days)
    # Store bullets snapshot
    if bullets_snapshot:
        async with get_session() as session:
            from claw.models import Submission
            sub_row = await session.scalar(
                select(Submission).where(Submission.id == sub.id)
            )
            if sub_row:
                sub_row.tailored_bullets_snapshot = bullets_snapshot
    company = job.company if job else "?"
    await query.edit_message_text(
        f"✅ Applied to {company}\\! Follow\\-up in {settings.follow_up_days}d\\.",
        parse_mode="MarkdownV2",
    )
```

- [ ] **Step 6: Wire `/apply` in `claw/notify/telegram_app.py`**

Add import:
```python
from claw.notify.handlers import apply_command
```

Add handler:
```python
app.add_handler(CommandHandler("apply", apply_command))
```

- [ ] **Step 7: Run tests**

```
conda run -n openclaw pytest tests/test_telegram_flow.py -v
```
Expected: all tests pass including `test_apply_command_missing_arg`.

- [ ] **Step 8: Commit**

```bash
git add claw/notify/handlers.py claw/notify/callbacks.py claw/notify/telegram_app.py tests/test_telegram_flow.py
git commit -m "feat: approval-gate /apply with PendingAction + apply_confirm callback"
```

---

## Task 9 — `/followups` and `/digest` commands

**Files:**
- Modify: `claw/notify/handlers.py`
- Modify: `claw/notify/telegram_app.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_telegram_flow.py`:

```python
@pytest.mark.asyncio
async def test_followups_command_no_results():
    from claw.notify.handlers import followups_command
    update = _make_update()
    context = _make_context()
    with patch("claw.config.settings") as mock_settings, \
         patch("claw.notify.handlers.get_session") as mock_gs:
        mock_settings.telegram_allowed_user_id = 12345
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        mock_session.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))
        mock_gs.return_value = mock_session
        await followups_command(update, context)
    update.message.reply_text.assert_called_once()
    assert "due" in update.message.reply_text.call_args[0][0].lower() or \
           "no" in update.message.reply_text.call_args[0][0].lower()
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_telegram_flow.py::test_followups_command_no_results -v
```
Expected: `ImportError` — `followups_command` not in handlers.

- [ ] **Step 3: Add `followups_command` to `claw/notify/handlers.py`**

```python
async def followups_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    now = datetime.utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Submission)
                .join(Submission, Submission.job_id == Job.id)
                .where(
                    Submission.follow_up_due <= now,
                    Submission.status == SubmissionStatus.submitted,
                )
                .order_by(Submission.follow_up_due.asc())
                .limit(10)
            )
        ).all()

    if not rows:
        await update.message.reply_text("No follow-ups due. You're all caught up ✅")
        return

    from claw.notify.formatting import followup_reminder_card
    for job, sub in rows:
        await update.message.reply_text(
            followup_reminder_card(job, sub), parse_mode="MarkdownV2"
        )
```

- [ ] **Step 4: Add `digest_command` to `claw/notify/handlers.py`**

```python
async def digest_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    now = datetime.utcnow()

    async with get_session() as session:
        shortlisted_rows = (
            await session.execute(
                select(Job, Score, JobWorkflow)
                .join(Score, Score.job_id == Job.id)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(
                    JobWorkflow.stage == JobStage.shortlisted,
                    Submission.id.is_(None),
                    (JobWorkflow.snoozed_until.is_(None)) | (JobWorkflow.snoozed_until <= now),
                )
                .order_by(Score.total.desc())
                .limit(3)
            )
        ).all()

        followup_count = await session.scalar(
            select(func.count(Submission.id))
            .where(
                Submission.follow_up_due <= now,
                Submission.status == SubmissionStatus.submitted,
            )
        ) or 0

    from sqlalchemy import func

    class _JobWithScore:
        def __init__(self, job, score, wf):
            self.id = job.id
            self.company = job.company
            self.title = job.title
            self.location = job.location
            self.link = job.link
            self.score = score

    jobs_with_scores = [_JobWithScore(j, s, w) for j, s, w in shortlisted_rows]

    from claw.notify.formatting import digest_card
    card = digest_card(jobs_with_scores, followup_count=followup_count)
    await update.message.reply_text(card, parse_mode="MarkdownV2")
```

Add the missing import: `from sqlalchemy import func, select` — update the existing `from sqlalchemy import select` import in handlers.py to include `func`.

- [ ] **Step 5: Wire `/followups` and `/digest` in `claw/notify/telegram_app.py`**

Add imports:
```python
from claw.notify.handlers import digest_command, followups_command
```

Add handlers:
```python
app.add_handler(CommandHandler("digest", digest_command))
app.add_handler(CommandHandler("followups", followups_command))
```

- [ ] **Step 6: Run tests**

```
conda run -n openclaw pytest tests/test_telegram_flow.py -v
```
Expected: all tests pass.

- [ ] **Step 7: Commit**

```bash
git add claw/notify/handlers.py claw/notify/telegram_app.py tests/test_telegram_flow.py
git commit -m "feat: add /followups and /digest command handlers"
```

---

## Task 10 — APScheduler integration

**Files:**
- Create: `claw/scheduler/jobs.py`
- Modify: `claw/main.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_telegram_flow.py`:

```python
def test_build_scheduler_returns_scheduler():
    from unittest.mock import MagicMock
    from claw.scheduler.jobs import build_scheduler
    app = MagicMock()
    scheduler = build_scheduler(app)
    assert scheduler is not None
    job_ids = [job.id for job in scheduler.get_jobs()]
    assert "daily_digest" in job_ids
    assert "followup_scan" in job_ids
```

- [ ] **Step 2: Run test to verify it fails**

```
conda run -n openclaw pytest tests/test_telegram_flow.py::test_build_scheduler_returns_scheduler -v
```
Expected: `ModuleNotFoundError` for `claw.scheduler.jobs`.

- [ ] **Step 3: Create `claw/scheduler/jobs.py`**

```python
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import func, select

from claw.config import settings
from claw.db import get_session
from claw.models import Job, JobStage, JobWorkflow, Score, Submission, SubmissionStatus

logger = logging.getLogger(__name__)


async def _send_daily_digest(app) -> None:
    now = datetime.utcnow()

    async with get_session() as session:
        shortlisted_rows = (
            await session.execute(
                select(Job, Score, JobWorkflow)
                .join(Score, Score.job_id == Job.id)
                .join(JobWorkflow, JobWorkflow.job_id == Job.id)
                .outerjoin(Submission, Submission.job_id == Job.id)
                .where(
                    JobWorkflow.stage == JobStage.shortlisted,
                    Submission.id.is_(None),
                    (JobWorkflow.snoozed_until.is_(None)) | (JobWorkflow.snoozed_until <= now),
                )
                .order_by(Score.total.desc())
                .limit(3)
            )
        ).all()

        followup_count = await session.scalar(
            select(func.count(Submission.id)).where(
                Submission.follow_up_due <= now,
                Submission.status == SubmissionStatus.submitted,
            )
        ) or 0

    class _J:
        def __init__(self, job, score, wf):
            self.id = job.id
            self.company = job.company
            self.title = job.title
            self.link = job.link
            self.score = score

    jobs = [_J(j, s, w) for j, s, w in shortlisted_rows]

    from claw.notify.formatting import digest_card

    card = digest_card(jobs, followup_count=followup_count)
    try:
        await app.bot.send_message(
            chat_id=settings.telegram_allowed_user_id,
            text=card,
            parse_mode="MarkdownV2",
        )
        logger.info("Daily digest sent: %d shortlisted, %d followups", len(jobs), followup_count)
    except Exception:
        logger.exception("Failed to send daily digest")


async def _send_followup_reminders(app) -> None:
    now = datetime.utcnow()
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Job, Submission)
                .join(Submission, Submission.job_id == Job.id)
                .where(
                    Submission.follow_up_due <= now,
                    Submission.status == SubmissionStatus.submitted,
                )
                .order_by(Submission.follow_up_due.asc())
                .limit(5)
            )
        ).all()

    if not rows:
        return

    from claw.notify.formatting import followup_reminder_card

    for job, sub in rows:
        try:
            await app.bot.send_message(
                chat_id=settings.telegram_allowed_user_id,
                text=followup_reminder_card(job, sub),
                parse_mode="MarkdownV2",
            )
        except Exception:
            logger.exception("Failed to send follow-up reminder for job_id=%s", job.id)


def build_scheduler(app) -> AsyncIOScheduler:
    tz = ZoneInfo(settings.timezone)
    hour, minute = (int(x) for x in settings.digest_time.split(":"))

    scheduler = AsyncIOScheduler(
        executors={"default": AsyncIOExecutor()},
        job_defaults={"max_instances": 1, "coalesce": True},
        timezone=tz,
    )
    scheduler.add_job(
        _send_daily_digest,
        trigger="cron",
        hour=hour,
        minute=minute,
        id="daily_digest",
        args=[app],
    )
    scheduler.add_job(
        _send_followup_reminders,
        trigger="interval",
        hours=4,
        id="followup_scan",
        args=[app],
    )
    return scheduler
```

- [ ] **Step 4: Update `claw/main.py` to start/stop scheduler**

```python
import asyncio
import logging
import signal

from claw.db import create_all_tables
from claw.logging import configure_logging
from claw.notify.telegram_app import build_application
from claw.scheduler.jobs import build_scheduler

logger = logging.getLogger(__name__)


async def _run():
    configure_logging()
    await create_all_tables()
    app = build_application()
    scheduler = build_scheduler(app)

    logger.info("Starting OpenClaw bot…")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    async with app:
        await app.start()
        await app.updater.start_polling(drop_pending_updates=True)
        scheduler.start()
        logger.info("Scheduler started (digest=%s IST, followup=4h)", __import__("claw.config", fromlist=["settings"]).settings.digest_time)
        await stop_event.wait()
        scheduler.shutdown(wait=False)
        await app.updater.stop()
        await app.stop()


def main():
    asyncio.run(_run())


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: Run test to verify it passes**

```
conda run -n openclaw pytest tests/test_telegram_flow.py::test_build_scheduler_returns_scheduler -v
```
Expected: `1 passed`.

- [ ] **Step 6: Run full test suite**

```
conda run -n openclaw pytest tests/ -v
```
Expected: all tests pass (scoring, skills, ingest, tracker transitions, prompts, telegram flow, pending actions).

- [ ] **Step 7: Commit**

```bash
git add claw/scheduler/jobs.py claw/main.py tests/test_telegram_flow.py
git commit -m "feat: APScheduler daily digest (09:00 IST) and follow-up scanner (4h interval)"
```

---

## Task 11 — PendingAction lifecycle tests

**Files:**
- Create: `tests/test_pending_actions.py`

- [ ] **Step 1: Create `tests/test_pending_actions.py`**

```python
import pytest
from datetime import datetime, timedelta
from sqlalchemy import select

from claw.models import ActionType, PendingAction


@pytest.mark.asyncio
async def test_create_pending_action(db_session):
    from claw.tracker.service import create_pending_action
    from unittest.mock import patch, AsyncMock

    # Patch get_session to use the test session
    async def fake_get_session():
        class _CM:
            async def __aenter__(self_):
                return db_session
            async def __aexit__(self_, *args):
                pass
        return _CM()

    with patch("claw.tracker.service.get_session", side_effect=fake_get_session):
        action = await create_pending_action(ActionType.mark_applied, {"job_id": "abc"})

    assert action.action_type == ActionType.mark_applied
    assert action.payload["job_id"] == "abc"
    assert action.expires_at > datetime.utcnow()
    assert action.resolved_at is None


@pytest.mark.asyncio
async def test_resolve_pending_action(db_session):
    from claw.tracker.service import create_pending_action, resolve_pending_action
    from unittest.mock import patch

    async def fake_get_session():
        class _CM:
            async def __aenter__(self_):
                return db_session
            async def __aexit__(self_, *args):
                pass
        return _CM()

    with patch("claw.tracker.service.get_session", side_effect=fake_get_session):
        action = await create_pending_action(ActionType.snooze_job, {"job_id": "xyz"})
        resolved = await resolve_pending_action(action.id, outcome="confirmed")

    assert resolved is not None
    assert resolved.outcome == "confirmed"
    assert resolved.resolved_at is not None


@pytest.mark.asyncio
async def test_resolve_expired_action(db_session):
    from claw.tracker.service import resolve_pending_action

    # Insert an already-expired action directly
    expired_action = PendingAction(
        action_type=ActionType.reseed_profile,
        payload={},
        expires_at=datetime.utcnow() - timedelta(hours=1),
    )
    db_session.add(expired_action)
    await db_session.flush()

    async def fake_get_session():
        class _CM:
            async def __aenter__(self_):
                return db_session
            async def __aexit__(self_, *args):
                pass
        return _CM()

    from unittest.mock import patch
    with patch("claw.tracker.service.get_session", side_effect=fake_get_session):
        result = await resolve_pending_action(expired_action.id, outcome="confirmed")

    assert result is None  # expired → returns None


@pytest.mark.asyncio
async def test_resolve_missing_action(db_session):
    from claw.tracker.service import resolve_pending_action
    from unittest.mock import patch

    async def fake_get_session():
        class _CM:
            async def __aenter__(self_):
                return db_session
            async def __aexit__(self_, *args):
                pass
        return _CM()

    with patch("claw.tracker.service.get_session", side_effect=fake_get_session):
        result = await resolve_pending_action("nonexistent-id", outcome="confirmed")

    assert result is None
```

- [ ] **Step 2: Run tests**

```
conda run -n openclaw pytest tests/test_pending_actions.py -v
```
Expected: `4 passed`.

- [ ] **Step 3: Run full test suite one final time**

```
conda run -n openclaw pytest tests/ -v --tb=short
```
Expected: all tests green.

- [ ] **Step 4: Commit**

```bash
git add tests/test_pending_actions.py
git commit -m "test: add PendingAction lifecycle tests (create, resolve, expired, missing)"
```

---

## Self-Review

**Spec coverage check:**

| Spec item (Week 2) | Covered in plan |
|---|---|
| `resume/master_resume.yaml` loader + Pydantic validator | Task 1 + 3 |
| `generation/summary.py` | Task 4 |
| `generation/resume.py` | Task 3 |
| `generation/outreach.py` | Task 5 |
| Jinja2 prompt templates (5 variants) | Task 2 |
| `callbacks.py` + PendingAction lifecycle | Task 8 `apply_confirm`, Task 11 |
| `/pack` command | Task 7 |
| `/apply` approval-gated | Task 8 |
| `/followups` | Task 9 |
| `/profile reseed` (already implemented) | — already done in Week 1 |
| `scheduler/jobs.py` — APScheduler digest + followup | Task 10 |
| Golden-snapshot tests for prompts | Task 2 + partial (render tests) |
| pytest-asyncio callback tests | Tasks 7, 8, 9, 11 |

**Placeholder scan:** No TBDs or "implement later" phrases present. All steps have working code.

**Type consistency check:**
- `GeneratedPack` is defined in Task 1 and used in Tasks 6 + 7 — consistent field names (`summary`, `bullets`, `outreach`).
- `pack_card(job, pack)` defined in Task 6, called in Task 7 — signature matches.
- `digest_card(jobs, followup_count=...)` defined in Task 6, called in Tasks 9 and 10 — consistent.
- `followup_reminder_card(job, sub)` defined in Task 6, called in Tasks 9 and 10 — consistent.
- `generate_bullets(job, resume)` returns `list[str]`, consumed as `bullets` in `GeneratedPack` — consistent.
- `build_scheduler(app)` in Task 10 returns `AsyncIOScheduler`, imported in `main.py` — consistent.
