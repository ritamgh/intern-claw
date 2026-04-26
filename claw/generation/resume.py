import os

import yaml
from jinja2 import Environment, FileSystemLoader

from claw.config import MASTER_RESUME_PATH, resolve_app_path
from claw.llm import complete
from claw.schemas import BulletList, Education, Experience, Project, ResumeData
from claw.tracing import model_summary, traceable

_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(_PROMPTS_DIR))


@traceable(
    run_type="tool",
    name="generation.load_resume",
    process_outputs=lambda output: {
        "name": output.name,
        "experience_count": len(output.experience),
        "project_count": len(output.projects),
        "skill_count": len(output.skills),
    },
)
def load_resume(path: str = str(MASTER_RESUME_PATH)) -> ResumeData:
    resume_path = resolve_app_path(path)
    if resume_path.suffix not in {".yaml", ".yml"}:
        raise ValueError(
            f"load_resume expects a YAML file, got: {path!r}. "
            "Update resume_path via /profile set resume_path=resume/master_resume.yaml"
        )
    with resume_path.open() as f:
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


@traceable(
    run_type="chain",
    name="generation.bullets",
    process_inputs=lambda inputs: {
        "job": model_summary(inputs.get("job")),
        "resume_name": getattr(inputs.get("resume"), "name", None),
    },
    process_outputs=lambda output: {"bullet_count": len(output), "bullets": output},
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
