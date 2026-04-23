from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Telegram
    telegram_token: str
    telegram_allowed_user_id: int

    # LLM providers
    anthropic_api_key: str = ""
    openai_api_key: str = ""

    # Model overrides
    model_orchestrate: str = "claude-opus-4-7"
    model_score_reason: str = "claude-sonnet-4-6"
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

    # Platform scrapers
    platform_ingest_enabled: bool = True
    platform_score_notify_threshold: float = 40.0

    def model_for(self, task: str) -> str:
        mapping = {
            "orchestrate": self.model_orchestrate,
            "score_reason": self.model_score_reason,
            "extract": self.model_extract,
            "summary": self.model_summary,
            "bullets": self.model_bullets,
            "outreach": self.model_outreach,
        }
        return mapping[task]

    def fallback_for(self, task: str) -> str:
        return "claude-haiku-4-5-20251001"


settings = Settings()
