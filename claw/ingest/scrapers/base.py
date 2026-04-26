from __future__ import annotations

from dataclasses import asdict, dataclass

from claw.config import settings

DEFAULT_SCRAPER_QUERY = (
    '"Software Engineer Intern" OR "ML Engineer Intern" OR "AI Engineer Intern" OR '
    '"Product Engineer Intern" OR "Junior Software Engineer" OR "New Grad Software Engineer"'
)


@dataclass
class ScraperConfig:
    query: str
    location: str
    results_per_site: int = 20
    yc_batch_size: int = settings.yc_batch_size
    score_threshold: float = 40.0
    jobspy_hours_old: int | None = settings.platform_jobspy_hours_old
    jobspy_max_pages: int = settings.platform_jobspy_max_pages
    country_indeed: str | None = None
    yc_enabled: bool = settings.yc_ingest_enabled
    linkedin_enabled: bool = True
    indeed_enabled: bool = True
    glassdoor_enabled: bool = True
    naukri_enabled: bool = True

    def __post_init__(self) -> None:
        if self.country_indeed is None:
            self.country_indeed = _jobspy_country_for_location(self.location)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> ScraperConfig:
        valid = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in valid})

    @classmethod
    def from_profile(cls, profile: object) -> ScraperConfig:
        roles: list[str] = getattr(profile, "preferred_roles", []) or []
        locations: list[str] = getattr(profile, "preferred_locations", []) or []

        role_terms = [term for term in roles if term]
        if role_terms:
            supplemental = [
                "Software Engineer Intern",
                "ML Engineer Intern",
                "AI Engineer Intern",
                "Product Engineer Intern",
                "Junior Software Engineer",
                "New Grad Software Engineer",
            ]
            query_terms = list(dict.fromkeys(role_terms + supplemental))[:6]
            query = " OR ".join(f'"{t}"' for t in query_terms)
        else:
            query = DEFAULT_SCRAPER_QUERY
        location = locations[0] if locations else "India"

        return cls(
            query=query,
            location=location,
            yc_enabled=settings.yc_ingest_enabled,
            yc_batch_size=settings.yc_batch_size,
            score_threshold=settings.platform_score_notify_threshold,
            jobspy_hours_old=settings.platform_jobspy_hours_old,
            jobspy_max_pages=settings.platform_jobspy_max_pages,
        )

    @classmethod
    def merged_for_profile(
        cls,
        profile: object,
        overrides: dict | None = None,
    ) -> ScraperConfig:
        valid_keys = set(cls.__dataclass_fields__)
        merged = cls.from_profile(profile).to_dict()

        profile_overrides = getattr(profile, "scraper_config", None)
        if isinstance(profile_overrides, dict):
            merged.update({k: v for k, v in profile_overrides.items() if k in valid_keys})
        if isinstance(overrides, dict):
            merged.update({k: v for k, v in overrides.items() if k in valid_keys})

        return cls(**merged)


def _jobspy_country_for_location(location: str) -> str | None:
    normalized = location.casefold()
    india_signals = (
        "india",
        "bangalore",
        "bengaluru",
        "delhi",
        "gurgaon",
        "gurugram",
        "hyderabad",
        "mumbai",
        "pune",
        "chennai",
        "kolkata",
        "noida",
    )
    if any(signal in normalized for signal in india_signals):
        return "india"
    return None
