from rapidfuzz import fuzz

MATCH_THRESHOLD = 75  # token_set_ratio threshold for a "hit"


def normalize(skill: str) -> str:
    return skill.lower().strip()


def fuzzy_match_skills(job_skills: list[str], profile_skills: list[str]) -> float:
    """
    Returns a [0, 1] overlap ratio using RapidFuzz token_set_ratio.

    For each job skill, if *any* profile skill scores >= MATCH_THRESHOLD, it's a hit.
    Final ratio = hits / len(job_skills), clamped to [0, 1].
    """
    if not job_skills or not profile_skills:
        return 0.0

    norm_profile = [normalize(s) for s in profile_skills]
    hits = 0
    for js in job_skills:
        njs = normalize(js)
        for ps in norm_profile:
            if fuzz.token_set_ratio(njs, ps) >= MATCH_THRESHOLD:
                hits += 1
                break

    return hits / len(job_skills)
