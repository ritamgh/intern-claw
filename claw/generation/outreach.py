import os
from typing import Literal

from jinja2 import Environment, FileSystemLoader

from claw.llm import complete
from claw.schemas import ResumeData
from claw.tracing import compact_text, model_summary, traceable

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


@traceable(
    run_type="chain",
    name="generation.outreach",
    process_inputs=lambda inputs: {
        "kind": inputs.get("kind"),
        "job": model_summary(inputs.get("job")),
        "resume_name": getattr(inputs.get("resume"), "name", None),
        "days_since": inputs.get("days_since"),
    },
    process_outputs=lambda output: {"outreach": compact_text(output, limit=1000)},
)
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
