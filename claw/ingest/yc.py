# Re-export shim — content moved to claw/ingest/scrapers/yc
from claw.ingest.scrapers.yc import (
    _INTERN_SIGNALS as _INTERN_SIGNALS,
)
from claw.ingest.scrapers.yc import (
    _SENIOR_SIGNALS as _SENIOR_SIGNALS,
)
from claw.ingest.scrapers.yc import (
    _is_intern_relevant as _is_intern_relevant,
)
from claw.ingest.scrapers.yc import (
    _parse_job_links as _parse_job_links,
)
from claw.ingest.scrapers.yc import (
    _parse_job_links_regex as _parse_job_links_regex,
)
from claw.ingest.scrapers.yc import (
    scrape_yc_jobs as scrape_yc_jobs,
)

__all__ = ["scrape_yc_jobs"]
