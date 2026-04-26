import logging
import re

import structlog

from claw.config import settings

_PII_KEYS = re.compile(r"(email|phone|address|resume_\w+)", re.IGNORECASE)
_PII_VALUES = re.compile(r"(\b[\w.+-]+@[\w-]+\.\w+\b)", re.IGNORECASE)


def _redact_pii(_, __, event_dict: dict) -> dict:
    """Structlog processor: mask PII fields and email-like values."""
    for key in list(event_dict.keys()):
        if _PII_KEYS.search(key):
            event_dict[key] = "[REDACTED]"
    for key, val in event_dict.items():
        if isinstance(val, str) and _PII_VALUES.search(val):
            event_dict[key] = _PII_VALUES.sub("[REDACTED]", val)
    return event_dict


def configure_logging():
    level = getattr(logging, settings.log_level)
    logging.basicConfig(
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
        level=level,
        force=True,
    )

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact_pii,
            structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
