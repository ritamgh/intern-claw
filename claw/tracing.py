import os
from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

try:
    from langsmith import traceable as _langsmith_traceable
except Exception:  # pragma: no cover - exercised only when optional import is absent
    _langsmith_traceable = None


def configure_langsmith() -> bool:
    """Populate LangSmith env vars from settings and return whether tracing is enabled."""
    from claw.config import settings

    if settings.langsmith_api_key:
        os.environ.setdefault("LANGSMITH_API_KEY", settings.langsmith_api_key)
    if settings.langsmith_project:
        os.environ.setdefault("LANGSMITH_PROJECT", settings.langsmith_project)
    if settings.langsmith_endpoint:
        os.environ.setdefault("LANGSMITH_ENDPOINT", settings.langsmith_endpoint)

    if settings.langsmith_tracing:
        os.environ.setdefault("LANGSMITH_TRACING", "true")

    return (
        os.environ.get("LANGSMITH_TRACING", "").lower() == "true"
        and bool(os.environ.get("LANGSMITH_API_KEY"))
    )


def traceable(*args: Any, **kwargs: Any):
    """LangSmith traceable decorator with a no-op fallback for unconfigured installs."""
    if _langsmith_traceable is not None and configure_langsmith():
        return _langsmith_traceable(*args, **kwargs)

    if args and callable(args[0]) and len(args) == 1 and not kwargs:
        return args[0]

    def decorator(func: F) -> F:
        return func

    return decorator


def compact_text(value: object, *, limit: int = 500) -> str:
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... <truncated {len(text) - limit} chars>"


def model_summary(value: object) -> dict[str, object]:
    return {
        "type": type(value).__name__,
        "id": getattr(value, "id", None),
        "job_id": getattr(value, "job_id", None),
        "company": getattr(value, "company", None),
        "title": getattr(value, "title", None),
    }
