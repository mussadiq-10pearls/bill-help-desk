"""Optional OpenAI text-LLM helpers for bill parsing and Q&A."""

from __future__ import annotations

import os
from typing import Any
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


class TextLLMError(RuntimeError):
    """A clear, user-visible text-generation failure."""


def _api_key() -> str:
    return os.getenv("OPENAI_API_KEY", "").strip() or os.getenv("API_KEY", "").strip()


def openai_text_call(
    prompt: str,
    *,
    temperature: float | None = None,
    json_response: bool = False,
    reasoning_effort: str | None = None,
) -> str | None:
    """Call the configured OpenAI text model and raise exact provider failures."""
    provider = os.getenv("MODEL_PROVIDER", "openai").strip().lower()
    if provider not in {"openai", ""}:
        raise TextLLMError(
            f"Unsupported MODEL_PROVIDER='{provider}'. OpenAI text generation requires 'openai'."
        )

    api_key = _api_key()
    if not api_key:
        raise TextLLMError(
            "Missing OPENAI_API_KEY or API_KEY. Configure it in source/.env "
            "or the current process environment."
        )

    model = os.getenv("TEXT_MODEL", "gpt-6-luna").strip() or "gpt-6-luna"

    try:
        from openai import OpenAI, OpenAIError
    except ImportError:
        raise TextLLMError("The OpenAI Python package is not installed.")

    try:
        client = OpenAI(api_key=api_key)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }
        effort = (
            reasoning_effort
            if reasoning_effort is not None
            else os.getenv("REASONING_EFFORT", "low")
        )
        effort = effort.strip().lower()
        if effort:
            kwargs["reasoning_effort"] = effort
        if temperature is not None:
            kwargs["temperature"] = temperature
        elif effort in {"", "none"}:
            kwargs["temperature"] = 0.0
        kwargs["seed"] = 42
        if json_response:
            kwargs["response_format"] = {"type": "json_object"}

        response = client.chat.completions.create(**kwargs)
        content = response.choices[0].message.content
        return content.strip() if content else None
    except OpenAIError as exc:
        raise TextLLMError(
            f"OpenAI API error ({exc.__class__.__name__}): {exc}"
        ) from exc
    except Exception as exc:
        raise TextLLMError(
            f"Text generation failed ({exc.__class__.__name__}): {exc}"
        ) from exc
