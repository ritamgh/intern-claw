# Re-export shim — content moved to claw/ingest/scrapers/gmail
from claw.ingest.scrapers.gmail import (
    _ATS_PATTERNS as _ATS_PATTERNS,
)
from claw.ingest.scrapers.gmail import (
    _ATS_RE as _ATS_RE,
)
from claw.ingest.scrapers.gmail import (
    _GMAIL_SCOPES as _GMAIL_SCOPES,
)
from claw.ingest.scrapers.gmail import (
    _SENIOR_SIGNALS as _SENIOR_SIGNALS,
)
from claw.ingest.scrapers.gmail import (
    _build_service as _build_service,
)
from claw.ingest.scrapers.gmail import (
    _decode_body as _decode_body,
)
from claw.ingest.scrapers.gmail import (
    _extract_job_urls as _extract_job_urls,
)
from claw.ingest.scrapers.gmail import (
    _header as _header,
)
from claw.ingest.scrapers.gmail import (
    _mark_message_read as _mark_message_read,
)
from claw.ingest.scrapers.gmail import (
    auth as auth,
)
from claw.ingest.scrapers.gmail import (
    scrape_gmail_jobs as scrape_gmail_jobs,
)

__all__ = ["auth", "scrape_gmail_jobs"]
