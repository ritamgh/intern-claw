import os
from unittest.mock import AsyncMock, patch

import pytest
from jinja2 import Environment, FileSystemLoader

from claw.schemas import BulletList, Education, Experience, GeneratedPack, Project, ResumeData

PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "claw", "prompts")


def _env() -> Environment:
    return Environment(loader=FileSystemLoader(PROMPTS_DIR))


def test_resume_data_round_trips():
    rd = ResumeData(
        name="Ritam",
        summary="AI student",
        education=[
            Education(
                institution="SRM", degree="B.Tech", field="AI", period="2023-2027", gpa="8.83"
            )
        ],
        experience=[Experience(company="Acme", role="Intern", period="2025", bullets=["Built X"])],
        projects=[Project(name="DeanBot", tags=["RAG"], bullets=["Used FAISS"])],
        skills=["Python", "PyTorch"],
    )
    assert rd.name == "Ritam"
    assert rd.experience[0].company == "Acme"


def test_generated_pack_fields():
    gp = GeneratedPack(summary="Nice role", bullets=["• Built X", "• Led Y"], outreach="Hi there")
    assert len(gp.bullets) == 2


def test_role_summary_renders():
    tmpl = _env().get_template("role_summary.jinja")
    out = tmpl.render(
        company="Acme",
        title="ML Intern",
        location="Remote",
        description="We build AI tools.",
        skills=["Python", "PyTorch"],
    )
    assert "Acme" in out
    assert "ML Intern" in out
    assert "untrusted content" in out
    assert "<job_posting>" in out


def test_resume_bullets_renders():
    tmpl = _env().get_template("resume_bullets.jinja")
    out = tmpl.render(
        company="Acme",
        title="ML Intern",
        job_skills=["Python"],
        description="Build models.",
        experience=[{"company": "X", "role": "Intern", "period": "2025", "bullets": ["Did Y"]}],
        projects=[{"name": "Z", "tags": ["AI"], "bullets": ["Built W"]}],
    )
    assert "Acme" in out
    assert "untrusted content" in out
    assert "<job_posting>" in out


def test_outreach_cold_renders():
    tmpl = _env().get_template("outreach_cold.jinja")
    out = tmpl.render(
        company="Acme",
        title="ML Intern",
        description="AI startup.",
        name="Ritam",
        summary="AI student",
        skills=["Python"],
        top_achievement="Built X with 97% accuracy",
    )
    assert "Ritam" in out
    assert "untrusted content" in out
    assert "<job_posting>" in out


def test_outreach_followup_renders():
    tmpl = _env().get_template("outreach_followup.jinja")
    out = tmpl.render(company="Acme", title="ML Intern", name="Ritam", days_since=7)
    assert "Ritam" in out


def test_outreach_thankyou_renders():
    tmpl = _env().get_template("outreach_thankyou.jinja")
    out = tmpl.render(company="Acme", title="ML Intern", name="Ritam")
    assert "Ritam" in out


def test_load_resume_reads_yaml():
    from claw.generation.resume import load_resume

    resume = load_resume("resume/master_resume.yaml")
    assert resume.name == "Ritam Ghosh"
    assert len(resume.experience) > 0
    assert len(resume.projects) > 0
    assert "Python" in resume.skills


@pytest.mark.asyncio
async def test_generate_bullets_calls_llm():
    from types import SimpleNamespace

    from claw.generation.resume import generate_bullets, load_resume

    job = SimpleNamespace(
        company="Acme",
        title="ML Intern",
        description="Build models.",
        extracted_skills=["Python", "PyTorch"],
    )
    resume = load_resume("resume/master_resume.yaml")
    fake_result = BulletList(bullets=["• Built X", "• Led Y", "• Improved Z", "• Shipped W"])
    with patch("claw.generation.resume.complete", new_callable=AsyncMock, return_value=fake_result):
        result = await generate_bullets(job, resume)
    assert len(result) == 4
    assert all(isinstance(b, str) for b in result)


@pytest.mark.asyncio
async def test_generate_summary_calls_llm():
    from types import SimpleNamespace

    from claw.generation.summary import generate_summary

    job = SimpleNamespace(
        company="Acme",
        title="ML Intern",
        location="Remote",
        description="We build AI tools for enterprises.",
    )
    profile = SimpleNamespace(skill_keywords=["Python", "PyTorch"])
    with patch(
        "claw.generation.summary.complete",
        new_callable=AsyncMock,
        return_value="Great role at Acme.",
    ):
        result = await generate_summary(job, profile)
    assert len(result) > 0


@pytest.mark.asyncio
async def test_generate_outreach_cold():
    from types import SimpleNamespace

    from claw.generation.outreach import generate_outreach
    from claw.schemas import Experience, ResumeData

    resume = ResumeData(
        name="Ritam",
        summary="AI student",
        skills=["Python"],
        experience=[
            Experience(
                company="Acme", role="Intern", period="2025", bullets=["Built X with 97% accuracy"]
            )
        ],
    )
    job = SimpleNamespace(
        company="Startup", title="ML Intern", description="We build agents.", location="Remote"
    )
    with patch(
        "claw.generation.outreach.complete", new_callable=AsyncMock, return_value="Hi there..."
    ):
        result = await generate_outreach("cold", job, resume)
    assert isinstance(result, str)
    assert len(result) > 0


@pytest.mark.asyncio
async def test_generate_outreach_followup():
    from types import SimpleNamespace

    from claw.generation.outreach import generate_outreach
    from claw.schemas import ResumeData

    resume = ResumeData(name="Ritam", summary="AI student")
    job = SimpleNamespace(company="Startup", title="ML Intern", description="", location="Remote")
    with patch(
        "claw.generation.outreach.complete", new_callable=AsyncMock, return_value="Following up..."
    ):
        result = await generate_outreach("followup", job, resume, days_since=7)
    assert isinstance(result, str)


def test_pack_card_formats():
    from types import SimpleNamespace

    from claw.notify.formatting import pack_card

    job = SimpleNamespace(
        id="abc123",
        company="Acme",
        title="ML Intern",
        location="Remote",
        link="https://example.com",
    )
    pack = SimpleNamespace(
        summary="Great role at Acme.",
        bullets=["• Built X", "• Led Y", "• Improved Z", "• Shipped W"],
        outreach="Hi, I'm interested...",
    )
    card = pack_card(job, pack)
    assert "Acme" in card
    assert "Built X" in card
    assert "interested" in card


def test_digest_card_formats():
    from types import SimpleNamespace

    from claw.notify.formatting import digest_card

    jobs = [
        SimpleNamespace(
            id=f"id{i}",
            company=f"Co{i}",
            title="Intern",
            location="Remote",
            link=f"https://example.com/{i}",
            score=SimpleNamespace(total=80 - i * 5),
        )
        for i in range(3)
    ]
    card = digest_card(jobs, followup_count=2)
    assert "Co0" in card
    assert "2" in card


def test_load_resume_rejects_non_yaml():
    from claw.generation.resume import load_resume

    with pytest.raises(ValueError, match="YAML file"):
        load_resume("resume/master_resume.pdf")
