from claw.ingest.scrapers.base import ScraperConfig
from claw.ingest.scrapers.jobspy_adapter import scrape_jobspy
from claw.ingest.scrapers.naukri import scrape_naukri
from claw.models import Job

__all__ = ["ScraperConfig", "scrape_all_platforms", "scrape_jobspy", "scrape_naukri"]


async def scrape_all_platforms(
    config: ScraperConfig,
) -> dict[str, list[tuple[Job, bool]]]:
    """
    Run all enabled platform scrapers sequentially.
    Returns results keyed by site name: 'linkedin', 'indeed', 'glassdoor', 'naukri'.
    """
    results: dict[str, list[tuple[Job, bool]]] = {}

    if config.linkedin_enabled or config.indeed_enabled or config.glassdoor_enabled:
        jobspy_results = await scrape_jobspy(config)
        results.update(jobspy_results)

    if config.naukri_enabled:
        results["naukri"] = await scrape_naukri(config)

    return results
