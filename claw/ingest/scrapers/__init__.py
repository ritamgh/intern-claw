import asyncio

from claw.ingest.scrapers.base import ScraperConfig
from claw.ingest.scrapers.jobspy_adapter import scrape_jobspy
from claw.ingest.scrapers.naukri import scrape_naukri
from claw.ingest.scrapers.qualification import ScraperResults, ScraperStats
from claw.ingest.scrapers.yc import scrape_yc_jobs
from claw.models import Job
from claw.tracing import traceable

__all__ = [
    "ScraperConfig",
    "scrape_all_platforms",
    "scrape_jobspy",
    "scrape_naukri",
    "scrape_yc_jobs",
]


def _trace_scrape_all_inputs(inputs: dict[str, object]) -> dict[str, object]:
    config = inputs.get("config")
    return {
        "query": getattr(config, "query", None),
        "location": getattr(config, "location", None),
        "results_per_site": getattr(config, "results_per_site", None),
        "yc_enabled": getattr(config, "yc_enabled", None),
        "linkedin_enabled": getattr(config, "linkedin_enabled", None),
        "indeed_enabled": getattr(config, "indeed_enabled", None),
        "glassdoor_enabled": getattr(config, "glassdoor_enabled", None),
        "naukri_enabled": getattr(config, "naukri_enabled", None),
    }


def _trace_scrape_all_outputs(output: object) -> dict[str, object]:
    if not isinstance(output, dict):
        return {"result_type": type(output).__name__}
    return {
        site: {
            "accepted": len(jobs),
            "new": sum(1 for _job, is_new in jobs if is_new),
        }
        for site, jobs in output.items()
    }


@traceable(
    run_type="chain",
    name="scrapers.all_platforms",
    process_inputs=_trace_scrape_all_inputs,
    process_outputs=_trace_scrape_all_outputs,
)
async def scrape_all_platforms(
    config: ScraperConfig,
    *,
    profile: object | None = None,
) -> dict[str, list[tuple[Job, bool]]]:
    """
    Run all enabled job scrapers concurrently.
    Returns results keyed by site name: 'yc', 'linkedin', 'indeed', 'glassdoor', 'naukri'.
    """
    stats = ScraperStats()
    results: ScraperResults = ScraperResults(stats=stats)
    tasks = []

    if config.yc_enabled:
        if profile is None:
            tasks.append(("yc", scrape_yc_jobs(batch_size=config.yc_batch_size)))
        else:
            tasks.append(
                (
                    "yc",
                    scrape_yc_jobs(
                        batch_size=config.yc_batch_size,
                        profile=profile,
                        score_threshold=config.score_threshold,
                        stats=stats,
                    ),
                )
            )

    if config.linkedin_enabled or config.indeed_enabled or config.glassdoor_enabled:
        if profile is None:
            tasks.append(("jobspy", scrape_jobspy(config)))
        else:
            tasks.append(("jobspy", scrape_jobspy(config, profile=profile, stats=stats)))

    if config.naukri_enabled:
        if profile is None:
            tasks.append(("naukri", scrape_naukri(config)))
        else:
            tasks.append(("naukri", scrape_naukri(config, profile=profile, stats=stats)))

    for name, scraper_results in zip(
        [name for name, _ in tasks],
        await asyncio.gather(*(task for _, task in tasks)),
        strict=True,
    ):
        if name == "jobspy":
            results.update(scraper_results)
        else:
            results[name] = scraper_results

    return results
