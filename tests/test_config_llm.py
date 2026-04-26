from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from claw.config import Settings
from claw.schemas import JobExtract


def _settings(**overrides) -> Settings:
    return Settings(telegram_token="token", telegram_allowed_user_id=1, **overrides)


def test_digest_time_requires_hh_mm():
    with pytest.raises(ValidationError, match="HH:MM"):
        _settings(digest_time="9")


def test_runtime_path_defaults_are_project_absolute():
    from claw.config import APP_ROOT

    settings = _settings()

    assert settings.database_url == f"sqlite+aiosqlite:///{APP_ROOT / 'claw.db'}"
    assert settings.gmail_credentials_file == str(APP_ROOT / "credentials.json")
    assert settings.gmail_token_file == str(APP_ROOT / "token.json")
    assert settings.backup_dir == str(APP_ROOT / "backups")


def test_relative_runtime_overrides_resolve_from_project_root():
    from claw.config import APP_ROOT

    settings = _settings(
        database_url="sqlite+aiosqlite:///data/app.db",
        gmail_credentials_file="secrets/credentials.json",
        gmail_token_file="state/token.json",
        backup_dir="state/backups",
    )

    assert settings.database_url == f"sqlite+aiosqlite:///{APP_ROOT / 'data/app.db'}"
    assert settings.gmail_credentials_file == str(APP_ROOT / "secrets/credentials.json")
    assert settings.gmail_token_file == str(APP_ROOT / "state/token.json")
    assert settings.backup_dir == str(APP_ROOT / "state/backups")


def test_model_for_rejects_unknown_task():
    settings = _settings()
    with pytest.raises(ValueError, match="unknown llm task"):
        settings.model_for("typo_task")


def test_fallback_for_extract_stays_on_openai():
    settings = _settings()
    assert settings.fallback_for("extract").startswith("gpt-")


def test_fallback_for_score_reason_stays_on_anthropic():
    settings = _settings()
    assert settings.fallback_for("score_reason").startswith("claude")


def test_score_reason_defaults_to_haiku():
    settings = _settings()
    assert settings.model_for("score_reason") == "claude-haiku-4-5-20251001"


@pytest.mark.asyncio
async def test_complete_uses_provider_safe_fallback_for_schema_tasks():
    import claw.llm as llm

    success = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=JobExtract(
                        company="Acme",
                        title="Intern",
                        description="Build things.",
                        location="Remote",
                        link="https://example.com/job",
                        internship_flag=True,
                        extracted_skills=["Python"],
                    ).model_dump_json()
                )
            )
        ],
        usage=None,
    )

    with (
        patch.object(type(llm.settings), "model_for", return_value="gpt-5.4-nano"),
        patch.object(type(llm.settings), "fallback_for", return_value="gpt-5.4-mini"),
        patch(
            "claw.llm.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=[RuntimeError("primary failed"), success],
        ) as mock_completion,
    ):
        result = await llm.complete(
            "extract",
            messages=[{"role": "user", "content": "extract this"}],
            schema=JobExtract,
        )

    assert result.company == "Acme"
    assert mock_completion.await_args_list[0].kwargs["model"] == "gpt-5.4-nano"
    assert mock_completion.await_args_list[1].kwargs["model"] == "gpt-5.4-mini"
    assert mock_completion.await_args_list[1].kwargs["response_format"] is JobExtract


@pytest.mark.asyncio
async def test_complete_skips_retry_when_fallback_matches_primary():
    import claw.llm as llm

    with (
        patch.object(type(llm.settings), "model_for", return_value="gpt-5.4-nano"),
        patch.object(type(llm.settings), "fallback_for", return_value="gpt-5.4-nano"),
        patch(
            "claw.llm.litellm.acompletion",
            new_callable=AsyncMock,
            side_effect=RuntimeError("primary failed"),
        ) as mock_completion,
    ):
        with pytest.raises(RuntimeError, match="primary failed"):
            await llm.complete("extract", messages=[{"role": "user", "content": "extract this"}])

    assert mock_completion.await_count == 1
