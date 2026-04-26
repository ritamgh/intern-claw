from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_ROOT = Path(__file__).resolve().parent.parent
MASTER_RESUME_PATH = APP_ROOT / "resume" / "master_resume.yaml"


def resolve_app_path(path: str | Path) -> Path:
    """Resolve relative runtime paths from the project root, not process cwd."""
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return candidate
    return APP_ROOT / candidate


def _resolve_sqlite_url(url: str) -> str:
    if not url.startswith("sqlite") or ":///" not in url:
        return url

    scheme, db_path = url.split("///", maxsplit=1)
    if db_path in {":memory:", ""} or db_path.startswith("file:"):
        return url

    resolved = resolve_app_path(db_path)
    return f"{scheme}///{resolved}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=APP_ROOT / ".env", extra="ignore")

    # Telegram
    telegram_token: str
    telegram_allowed_user_id: int

    # LLM providers
    anthropic_api_key: str = ""
    openai_api_key: str = ""

    # LangSmith tracing
    langsmith_tracing: bool = False
    langsmith_api_key: str = ""
    langsmith_project: str = "internship-claw"
    langsmith_endpoint: str = ""

    # Model overrides
    model_orchestrate: str = "claude-opus-4-7"
    model_score_reason: str = "claude-haiku-4-5-20251001"
    model_extract: str = "gpt-5.4-nano"
    model_summary: str = "gpt-5.4-mini"
    model_bullets: str = "gpt-5.4-mini"
    model_outreach: str = "gpt-5.4-mini"

    # Database
    database_url: str = "sqlite+aiosqlite:///./claw.db"

    # App
    timezone: str = "Asia/Kolkata"
    digest_time: str = "09:00"
    follow_up_days: int = 6
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # YC/HN scraping
    yc_ingest_enabled: bool = True
    yc_batch_size: int = 20
    yc_score_notify_threshold: float = 40.0

    # Gmail integration
    gmail_enabled: bool = False
    gmail_credentials_file: str = "credentials.json"
    gmail_token_file: str = "token.json"
    gmail_recruiter_label: str = "Recruiters"

    # Backup
    backup_dir: str = "backups"
    backup_keep_days: int = 7

    # Job scrapers
    platform_ingest_enabled: bool = True
    platform_score_notify_threshold: float = 40.0
    platform_jobspy_hours_old: int = 24
    platform_jobspy_max_pages: int = 10

    @field_validator("digest_time")
    @classmethod
    def _validate_digest_time(cls, value: str) -> str:
        try:
            hour_str, minute_str = value.split(":", maxsplit=1)
            hour = int(hour_str)
            minute = int(minute_str)
        except ValueError as exc:
            raise ValueError("digest_time must be in HH:MM 24-hour format") from exc

        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("digest_time must be in HH:MM 24-hour format")

        return f"{hour:02d}:{minute:02d}"

    @field_validator("database_url")
    @classmethod
    def _resolve_database_url(cls, value: str) -> str:
        return _resolve_sqlite_url(value)

    @field_validator("gmail_credentials_file", "gmail_token_file", "backup_dir")
    @classmethod
    def _resolve_runtime_path(cls, value: str) -> str:
        return str(resolve_app_path(value))

    def model_for(self, task: str) -> str:
        mapping = {
            "orchestrate": self.model_orchestrate,
            "score_reason": self.model_score_reason,
            "extract": self.model_extract,
            "summary": self.model_summary,
            "bullets": self.model_bullets,
            "outreach": self.model_outreach,
        }
        if task not in mapping:
            raise ValueError(f"unknown llm task {task!r}. Valid tasks: {sorted(mapping)}")
        return mapping[task]

    @staticmethod
    def _provider_for_model(model: str) -> str:
        if model.startswith("claude"):
            return "anthropic"
        if model.startswith(("gpt-", "o")):
            return "openai"
        return "unknown"

    def fallback_for(self, task: str) -> str:
        primary = self.model_for(task)
        provider = self._provider_for_model(primary)

        if provider == "anthropic":
            return "claude-haiku-4-5-20251001"
        if provider == "openai":
            if task == "extract":
                return "gpt-5.4-mini" if primary != "gpt-5.4-mini" else "gpt-5.4-nano"
            return "gpt-5.4-nano" if primary != "gpt-5.4-nano" else primary
        return primary


settings = Settings()
