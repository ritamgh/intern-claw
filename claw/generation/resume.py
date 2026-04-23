import os

import yaml
from jinja2 import Environment, FileSystemLoader

from claw.llm import complete
from claw.schemas import BulletList, Education, Experience, Project, ResumeData

_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(_PROMPTS_DIR))


def load_resume(path: str = "resume/master_resume.yaml") -> ResumeData:
    if not path.endswith((".yaml", ".yml")):
        raise ValueError(
            f"load_resume expects a YAML file, got: {path!r}. "
            "Update resume_path via /profile set resume_path=resume/master_resume.yaml"
        )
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
