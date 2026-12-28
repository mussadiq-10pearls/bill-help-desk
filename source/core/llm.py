"""Optional OpenAI text-LLM helpers for bill parsing and Q&A."""

from __future__ import annotations

import os
import base64
from typing import Any
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


class TextLLMError(RuntimeError):
    """A clear, user-visible text-generation failure."""


class VisionLLMError(RuntimeError):
    """A clear, user-visible vision-generation failure."""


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


def openai_vision_history_call(image_path: str | Path) -> str | None:
    """Call the configured vision model for a history-only extraction."""
    provider = os.getenv("MODEL_PROVIDER", "openai").strip().lower()
    if provider not in {"openai", ""}:
        raise VisionLLMError(
            f"Unsupported MODEL_PROVIDER='{provider}'. OpenAI vision generation requires 'openai'."
        )

    api_key = _api_key()
    if not api_key:
        raise VisionLLMError(
            "Missing OPENAI_API_KEY or API_KEY. Configure it in source/.env "
            "or the current process environment."
        )

    model = (
        os.getenv("VISION_MODEL", "").strip()
        or os.getenv("TEXT_MODEL", "gpt-6-luna").strip()
        or "gpt-6-luna"
    )
    path = Path(image_path)
    if not path.is_file():
        raise VisionLLMError(f"Bill image not found: {path}")

    suffix = path.suffix.lower()
    mime_type = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }.get(suffix, "application/octet-stream")
    image_b64 = base64.b64encode(path.read_bytes()).decode("ascii")

    prompt = """
Return ONLY a JSON array named as the JSON array itself (for example, [{"month":"YYYY-MM","units":123,"bill_amount":456,"payment":789}]).
Do not include level 1 fields or any other top-level JSON.
Extract the printed bill history with fields:
- month: YYYY-MM
- units: kWh usage only, or null
- bill_amount: PKR bill amount or null
- payment: PKR payment amount or null

Read every graphical usage bar chart, including the month axis and kWh printed on or above each bar.
Keep kWh usage bars strictly separate from PKR billing/payment tables. Never place PKR amounts in units.
Use payment only for an explicitly printed payment value; do not confuse a bill amount or payable total with payment.
Cross-check any "FCA : <Mon-YY>" line if present and use it only as a bill/history month or month-context cross-check.
Preserve only printed months and values. Return null for unreadable or missing values. Strip currency symbols and strings.
"""

    try:
        from openai import OpenAI, OpenAIError
    except ImportError:
        raise VisionLLMError("The OpenAI Python package is not installed.")

    try:
        client = OpenAI(api_key=api_key)
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime_type};base64,{image_b64}",
                            },
                        },
                    ],
                }
            ],
            seed=42,
        )
        content = response.choices[0].message.content
        return content.strip() if content else None
    except OpenAIError as exc:
        raise VisionLLMError(
            f"OpenAI API error ({exc.__class__.__name__}): {exc}"
        ) from exc
    except Exception as exc:
        raise VisionLLMError(
            f"Vision generation failed ({exc.__class__.__name__}): {exc}"
        ) from exc
