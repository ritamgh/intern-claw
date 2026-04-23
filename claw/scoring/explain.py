import logging

from claw.llm import complete
from claw.schemas import ScoreBreakdown

logger = logging.getLogger(__name__)

_PROMPT = """You are reviewing an internship match score. Write exactly 2 sentences explaining
why this role is a good or poor match. Be specific about the strongest and weakest components.

Score breakdown:
- Skill match: {skill_match}/35
- Preference match: {preference}/20
- Internship suitability: {internship_suitability}/20
- Ease of application: {ease_of_application}/10
- Freshness: {freshness}/10
- Referral potential: {referral_potential}/5
- TOTAL: {total}/100

Role: {title} at {company} ({location})
"""


async def explain_score(breakdown: ScoreBreakdown, company: str, title: str, location: str) -> str:
    prompt = _PROMPT.format(
        skill_match=breakdown.skill_match,
        preference=breakdown.preference,
        internship_suitability=breakdown.internship_suitability,
        ease_of_application=breakdown.ease_of_application,
        freshness=breakdown.freshness,
        referral_potential=breakdown.referral_potential,
        total=breakdown.total,
        company=company,
        title=title,
        location=location,
    )
    reasoning = await complete(
        "score_reason",
        messages=[{"role": "user", "content": prompt}],
    )
    return reasoning.strip()
