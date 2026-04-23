from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class ScraperConfig:
    query: str
    location: str
    results_per_site: int = 20
    score_threshold: float = 40.0
    linkedin_enabled: bool = True
    indeed_enabled: bool = True
    glassdoor_enabled: bool = True
    naukri_enabled: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> ScraperConfig:
        valid = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in valid})

    @classmethod
    def from_profile(cls, profile: object) -> ScraperConfig:
        skills: list[str] = getattr(profile, "skill_keywords", []) or []
        roles: list[str] = getattr(profile, "preferred_roles", []) or []
        locations: list[str] = getattr(profile, "preferred_locations", []) or []

        terms = list(dict.fromkeys(roles + skills))[:6]
        query = " OR ".join(f'"{t}"' for t in terms) if terms else "software intern"
        location = locations[0] if locations else "India"

        return cls(query=query, location=location)
