import logging
import time
from typing import Literal, TypeVar, overload

import litellm
from pydantic import BaseModel

from claw.config import settings

logger = logging.getLogger(__name__)

TaskTag = Literal["orchestrate", "score_reason", "extract", "summary", "bullets", "outreach"]

T = TypeVar("T", bound=BaseModel)

# Suppress litellm verbose output unless DEBUG
litellm.suppress_debug_info = settings.log_level != "DEBUG"

# Pass keys from .env (pydantic-settings doesn't write to os.environ)
if settings.anthropic_api_key:
    litellm.anthropic_key = settings.anthropic_api_key
if settings.openai_api_key:
    litellm.openai_key = settings.openai_api_key


def _provider_family(model: str) -> str:
    if model.startswith("claude"):
        return "anthropic"
    if model.startswith(("gpt-", "o")):
        return "openai"
    return "unknown"


@overload
async def complete(
    task: TaskTag,
    *,
    messages: list[dict],
    schema: type[T],
) -> T: ...


@overload
async def complete(
    task: TaskTag,
    *,
    messages: list[dict],
    schema: None = None,
) -> str: ...


async def complete(
    task: TaskTag,
    *,
    messages: list[dict],
    schema: type[BaseModel] | None = None,
) -> str | BaseModel:
    model = settings.model_for(task)
    fallback = settings.fallback_for(task)
    start = time.monotonic()

    kwargs: dict = {"model": model, "messages": messages}
    if schema is not None:
        kwargs["response_format"] = schema

    try:
        response = await litellm.acompletion(**kwargs)
        cache_hit = getattr(response, "usage", None) and bool(
            getattr(response.usage, "prompt_tokens_details", {})
        )
    except Exception as exc:
        if fallback == model:
            logger.warning(
                "LLM call failed for task=%s model=%s: %s — no alternate fallback configured",
                task,
                model,
                exc,
            )
            raise
        if _provider_family(fallback) != _provider_family(model):
            logger.warning(
                "LLM call failed for task=%s model=%s: %s — skipping cross-provider fallback %s",
                task,
                model,
                exc,
                fallback,
            )
            raise
        logger.warning(
            "LLM call failed for task=%s model=%s: %s — trying fallback", task, model, exc
        )
        fallback_kwargs = dict(kwargs)
        fallback_kwargs["model"] = fallback
        response = await litellm.acompletion(**fallback_kwargs)
        model = fallback
        cache_hit = False

    latency = time.monotonic() - start
    usage = getattr(response, "usage", None)
    input_tokens = getattr(usage, "prompt_tokens", 0) if usage else 0

    logger.info(
        "llm_call task=%s model=%s input_tokens=%d cache_hit=%s latency=%.2fs",
        task,
        model,
        input_tokens,
        cache_hit,
        latency,
    )

    content = response.choices[0].message.content or ""

    if schema is not None:
        return schema.model_validate_json(content)

    return content
