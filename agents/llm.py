"""Groq calls shared by every agent: rate-limit retries, and JSON answers
validated by Pydantic plus a code check, with the error sent back to the model."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, TypeVar

from groq import AsyncGroq, RateLimitError
from pydantic import BaseModel, ValidationError

DEFAULT_MODEL = "openai/gpt-oss-120b"
RATE_LIMIT_WAITS = 8  # Groq's free tier limits tokens per minute; wait and retry this many times
JSON_ATTEMPTS = 3

Log = Callable[[str], None]
M = TypeVar("M", bound=BaseModel)


class AgentFailed(Exception):
    """An agent could not produce a valid answer."""


async def chat(client: AsyncGroq, log: Log, **request):
    """One Groq request. On a rate limit, say so, wait as long as Groq asks, and retry."""
    for attempt in range(RATE_LIMIT_WAITS + 1):
        try:
            return await client.chat.completions.create(**request)
        except RateLimitError as exc:
            if attempt == RATE_LIMIT_WAITS:
                raise
            wait = retry_after(exc)
            log(f"  ... Groq rate limit reached, waiting {wait:.0f}s (retry {attempt + 1}/{RATE_LIMIT_WAITS})")
            await asyncio.sleep(wait)


def retry_after(exc: RateLimitError) -> float:
    try:
        return min(max(float(exc.response.headers.get("retry-after", "")), 1.0), 90.0)
    except (ValueError, AttributeError):
        return 30.0


async def ask_json(
    client: AsyncGroq,
    model: str,
    messages: list[dict[str, Any]],
    answer_type: type[M],
    *,
    check: Callable[[M], list[str]] = lambda _: [],
    label: str,
    log: Log,
) -> M:
    """Ask for one JSON object of `answer_type`. `check` returns problems found by code
    (for example invented evidence ids); any problem is sent back and the model tries again."""
    for attempt in range(1, JSON_ATTEMPTS + 1):
        response = await chat(
            client, log, model=model, messages=messages, response_format={"type": "json_object"}, temperature=0
        )
        text = response.choices[0].message.content or ""
        try:
            answer = answer_type.model_validate_json(text)
            problems = check(answer)
            if problems:
                raise ValueError("; ".join(problems))
            return answer
        except (ValidationError, ValueError) as exc:
            log(f"  [{label}] answer attempt {attempt} rejected: {str(exc).splitlines()[0]}")
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": f"That answer is not valid: {exc}\nAnswer again with corrected JSON only."})
    raise AgentFailed(f"{label} did not produce a valid answer after {JSON_ATTEMPTS} attempts")


def schema_of(model_type: type[BaseModel]) -> str:
    return json.dumps(model_type.model_json_schema(), separators=(",", ":"))
