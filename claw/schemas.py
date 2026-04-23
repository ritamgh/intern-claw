import json

from pydantic import BaseModel, ValidationError


class JobExtract(BaseModel):
    """LLM-extracted structured fields from a job posting."""

    company: str
    title: str
    description: str
    location: str
    internship_flag: bool
    extracted_skills: list[str]
    posted_date: str | None = None  # ISO date string or None
    link: str | None = None  # application URL if found in content


class LLMSemanticScore(BaseModel):
    """Structured output returned by the LLM for semantic scoring dimensions."""

    skill_match: float  # 0-35
    preference: float  # 0-20
    internship_suitability: float  # 0-20
    reasoning: str  # 2-3 sentence rationale


class ScoreBreakdown(BaseModel):
    skill_match: float
    preference: float
    internship_suitability: float
    ease_of_application: float
    freshness: float
    referral_potential: float
    total: float
    reasoning: str = ""


class JobCard(BaseModel):
    job_id: str
    company: str
    title: str
    location: str
    total_score: float
    reasoning: str
    stage: str
    link: str


class ProfileData(BaseModel):
    name: str
    year: str
    college: str
    preferred_roles: list[str] = []
    preferred_locations: list[str] = []
    excluded_roles: list[str] = []
    skill_keywords: list[str] = []
    startup_themes: list[str] = []
    resume_path: str = "resume/master_resume.yaml"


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


def parse_generated_pack(raw: str | None) -> GeneratedPack | None:
    if not raw:
        return None

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None

    if isinstance(data, dict):
        try:
            return GeneratedPack.model_validate(data)
        except ValidationError:
            return None

    if isinstance(data, list) and all(isinstance(item, str) for item in data):
        # Backward compatibility for older rows that only stored tailored bullets.
        return GeneratedPack(summary="", bullets=data, outreach="")

    return None


def extract_saved_bullets(raw: str | None) -> list[str]:
    pack = parse_generated_pack(raw)
    if pack is not None:
        return pack.bullets
    return []
