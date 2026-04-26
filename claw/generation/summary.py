import os

from jinja2 import Environment, FileSystemLoader

from claw.llm import complete
from claw.tracing import compact_text, model_summary, traceable

_PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "prompts")


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(_PROMPTS_DIR))


@traceable(
    run_type="chain",
    name="generation.summary",
    process_inputs=lambda inputs: {
        "job": model_summary(inputs.get("job")),
        "profile_id": getattr(inputs.get("profile"), "id", None),
    },
    process_outputs=lambda output: {"summary": compact_text(output, limit=800)},
)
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
