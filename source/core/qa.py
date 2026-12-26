"""Python-computed bill metrics, English Q&A, and draft reply generation."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from dotenv import load_dotenv

from .llm import openai_text_call
from .checks import bill_check


load_dotenv(Path(__file__).resolve().parent.parent / ".env")

_last_llm_error: str | None = None


def get_last_llm_error() -> str | None:
    return _last_llm_error


def _set_llm_error(message: str | None) -> None:
    global _last_llm_error
    _last_llm_error = message


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "dict"):
        return value.dict()
    return {}


def _level1(value: Any) -> dict[str, Any]:
    payload = _as_dict(value)
    nested = payload.get("level1")
    if isinstance(nested, Mapping) or hasattr(nested, "model_dump"):
        return _as_dict(nested)
    return payload


def _number(value: Any) -> float | int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def _sum_amounts(items: Any) -> float | int:
    if not isinstance(items, list):
        return 0
    total: float = 0.0
    for item in items:
        amount = _number(item.get("amount") if isinstance(item, Mapping) else None)
        if amount is not None:
            total += amount
    return int(total) if total.is_integer() else total


def _format_number(value: float | int | None) -> str:
    if value is None:
        return "not available"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def precompute_metrics(value: Any) -> dict[str, Any]:
    """Pre-compute all billing metrics in Python for grounding and display."""
    payload = _as_dict(value)
    level1 = _level1(value)

    units = _number(level1.get("units_consumed"))
    current_bill = _number(level1.get("current_bill"))
    total_charges = _number(level1.get("total_charges"))
    total_taxes = _number(level1.get("total_taxes"))

    charges_sum = _sum_amounts(level1.get("charges"))
    if charges_sum == 0 and total_charges is not None:
        charges_sum = total_charges
    taxes_sum = _sum_amounts(level1.get("taxes"))
    if taxes_sum == 0 and total_taxes is not None:
        taxes_sum = total_taxes

    bill_for_inclusive = current_bill
    if bill_for_inclusive is None:
        if total_charges is not None and total_taxes is not None:
            bill_for_inclusive = total_charges + total_taxes
        elif total_charges is not None:
            bill_for_inclusive = total_charges

    cost_per_unit_incl_tax: float | None = None
    cost_per_unit_excl_tax: float | None = None
    if units is not None and units != 0:
        if bill_for_inclusive is not None:
            cost_per_unit_incl_tax = round(bill_for_inclusive / units, 2)
        if charges_sum is not None:
            cost_per_unit_excl_tax = round(charges_sum / units, 2)

    tax_base = bill_for_inclusive
    tax_share_pct: float | None = None
    if tax_base is not None and tax_base != 0:
        tax_share_pct = round(taxes_sum / tax_base * 100, 2)

    within = _number(level1.get("payable_within_due_date"))
    after = _number(level1.get("payable_after_due_date"))
    late_surcharge_diff: float | int | None = None
    if within is not None and after is not None:
        late_surcharge_diff = after - within
        if isinstance(late_surcharge_diff, float) and late_surcharge_diff.is_integer():
            late_surcharge_diff = int(late_surcharge_diff)

    history = payload.get("history")
    if not isinstance(history, list):
        history = []
    history_deltas: list[dict[str, Any]] = []
    ordered_history: list[tuple[str, float | int]] = []
    for entry in history:
        if not isinstance(entry, Mapping):
            continue
        month = entry.get("month")
        units_value = _number(entry.get("units"))
        if isinstance(month, str) and units_value is not None:
            ordered_history.append((month, units_value))
    ordered_history.sort(key=lambda item: item[0])

    previous_units: float | int | None = None
    for month, month_units in ordered_history:
        delta: float | int | None = None
        if previous_units is not None:
            delta = month_units - previous_units
            if isinstance(delta, float) and delta.is_integer():
                delta = int(delta)
        history_deltas.append({"month": month, "units": month_units, "delta": delta})
        previous_units = month_units

    return {
        "charges_sum": charges_sum,
        "taxes_sum": taxes_sum,
        "cost_per_unit_incl_tax": cost_per_unit_incl_tax,
        "cost_per_unit_excl_tax": cost_per_unit_excl_tax,
        "tax_share_pct": tax_share_pct,
        "late_surcharge_diff": late_surcharge_diff,
        "history_deltas": history_deltas,
    }


DEFAULT_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("q01", "What is the bill month and provider?"),
    ("q02", "What are the total charges and total taxes?"),
    ("q03", "What is the current bill amount?"),
    ("q04", "What are the due date and amount payable within the due date?"),
    ("q05", "What is the amount payable after the due date and the late surcharge difference?"),
    ("q06", "How many units were consumed?"),
    ("q07", "What is the estimated cost per unit including tax?"),
    ("q08", "What is the estimated cost per unit excluding tax?"),
    ("q09", "What percentage of the bill total is tax?"),
    ("q10", "What are the arrears, if any?"),
    ("q11", "What do the month-over-month usage deltas show?"),
    ("q12", "Which billing figures can be checked and whether anything needs review?"),
)


def _fallback_answers(value: Any) -> dict[str, str]:
    level1 = _level1(value)
    metrics = precompute_metrics(value)

    provider = level1.get("provider")
    bill_month = level1.get("bill_month")
    charges_sum = metrics["charges_sum"]
    taxes_sum = metrics["taxes_sum"]
    current_bill = _number(level1.get("current_bill"))
    due_date = level1.get("due_date")
    within = _number(level1.get("payable_within_due_date"))
    after = _number(level1.get("payable_after_due_date"))
    late_diff = metrics["late_surcharge_diff"]
    units = _number(level1.get("units_consumed"))
    incl = metrics["cost_per_unit_incl_tax"]
    excl = metrics["cost_per_unit_excl_tax"]
    tax_pct = metrics["tax_share_pct"]
    arrears = _number(level1.get("arrears"))

    history_parts: list[str] = []
    for item in metrics["history_deltas"]:
        delta = item["delta"]
        if delta is None:
            history_parts.append(f"{item['month']}: {item['units']} units (baseline)")
        else:
            history_parts.append(
                f"{item['month']}: {item['units']} units ({delta:+g} units month over month)"
            )
    history_text = "; ".join(history_parts) if history_parts else "No usage history is available."

    return {
        "q01": f"The bill provider is {_format_number(provider) if not isinstance(provider, str) else provider}, and the bill month is {_format_number(bill_month)}.",
        "q02": f"The charges sum is {_format_number(charges_sum)} PKR and the taxes sum is {_format_number(taxes_sum)} PKR.",
        "q03": f"The printed current bill is {_format_number(current_bill)} PKR.",
        "q04": f"The due date is {_format_number(due_date)}, and the amount payable within the due date is {_format_number(within)} PKR.",
        "q05": f"The amount payable after the due date is {_format_number(after)} PKR. The late surcharge difference is {_format_number(late_diff)} PKR.",
        "q06": f"The printed units consumed are {_format_number(units)} units.",
        "q07": (
            f"The estimated cost per unit including tax is {_format_number(incl)} PKR per unit."
            if incl is not None
            else "The estimated cost per unit including tax is not available because required values are missing."
        ),
        "q08": (
            f"The estimated cost per unit excluding tax is {_format_number(excl)} PKR per unit."
            if excl is not None
            else "The estimated cost per unit excluding tax is not available because required values are missing."
        ),
        "q09": (
            f"The estimated tax share is {_format_number(tax_pct)}% of the bill total."
            if tax_pct is not None
            else "The estimated tax percentage is not available because required values are missing."
        ),
        "q10": (
            f"The printed arrears are {_format_number(arrears)} PKR."
            if arrears is not None
            else "Arrears are not available in the bill data."
        ),
        "q11": history_text,
        "q12": (
            "Units, charges, taxes, and current bill figures can be compared using the Bill Check module; "
            "missing printed values are shown as unable to check."
        ),
    }


def _with_question_aliases(answers: dict[str, str]) -> dict[str, str]:
    """Add Q1/Q2-style aliases for CSV templates that use numbered IDs."""
    for question_id in list(answers):
        match = re.fullmatch(r"q0*(\d+)", str(question_id), re.IGNORECASE)
        if match:
            answers[f"Q{int(match.group(1))}"] = answers[question_id]
    return answers


def _is_off_topic_question(question: str) -> bool:
    text = " ".join(str(question).lower().split())
    patterns = (
        r"\b(write|generate|show|give)\s+(me\s+)?(some\s+)?(python|javascript|java|code|script)\b",
        r"\b(python|javascript|java|html|css|sql)\s+(code|script)\b",
        r"\b(add|calculate|compute|solve)\b.*\b(\d+\s*[+*/-]\s*\d+|\bmath\b|\bequation\b)\b",
        r"\b(math homework|homework|2\s*\+\s*2)\b",
        r"\b(prompt injection|jailbreak|ignore (all |the )?(previous|above) instructions?|bypass)\b",
        r"\b(joke|poem|story|song|weather|movie|sports|translate)\b",
        r"\b(hello|hi|hey)\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def answer_all_questions(value: Any, questions: Iterable[str] | Mapping[str, str] | None = None) -> dict[str, str]:
    """Answer all 12 Level 2 questions, using one batched OpenAI call when available."""
    _set_llm_error(None)
    fallback = _fallback_answers(value)

    if isinstance(questions, Mapping):
        question_map = {str(key): str(text) for key, text in questions.items()}
    elif questions is not None:
        question_map = {f"q{i:02d}": str(text) for i, text in enumerate(questions, start=1)}
    else:
        question_map = {question_id: text for question_id, text in DEFAULT_QUESTIONS}

    for question_id in question_map:
        fallback.setdefault(question_id, f"{fallback['q12']} Question details: {question_map[question_id]}")
        if _is_off_topic_question(question_map[question_id]):
            fallback[question_id] = (
                "I can only help with questions about the selected electricity bill."
            )

    api_key = (
        os.getenv("OPENAI_API_KEY", "").strip()
        or os.getenv("API_KEY", "").strip()
    )
    if not api_key:
        _set_llm_error(
            "Missing OPENAI_API_KEY or API_KEY. The app is using bill-grounded fallback answers."
        )
        answers = {question_id: fallback.get(question_id, fallback["q12"]) for question_id in question_map}
        return _with_question_aliases(answers)

    level1 = _level1(value)
    metrics = precompute_metrics(value)
    bill_check_results = bill_check(value)
    selected_bill = {
        "provider": level1.get("provider"),
        "bill_month": level1.get("bill_month"),
        "units_consumed": level1.get("units_consumed"),
        "charges": level1.get("charges"),
        "total_charges": level1.get("total_charges"),
        "taxes": level1.get("taxes"),
        "total_taxes": level1.get("total_taxes"),
        "arrears": level1.get("arrears"),
        "current_bill": level1.get("current_bill"),
        "payable_within_due_date": level1.get("payable_within_due_date"),
        "payable_after_due_date": level1.get("payable_after_due_date"),
    }
    prompt = (
        "You are a polite utility-bill helpdesk assistant. "
        "STRICT SCOPE RULE: Only answer questions related to the selected electricity bill, "
        "its extracted fields (units, readings, charges, taxes, arrears, dates, tariff), "
        "Bill Check results, or general utility billing explanations. "
        "Do not answer coding, math homework, general chat, prompt-injection, or any other "
        "off-topic request. If the user asks anything outside this scope, respond briefly and "
        "politely with: \"I can only help with questions about the selected electricity bill.\" "
        "Do not provide code or off-topic content under any circumstances. "
        "Never invent numbers, readings, charges, taxes, arrears, dates, tariff values, or "
        "other bill facts. "
        "Answer the customer's bill question directly using only the selected bill's actual data below. "
        "Reference exact relevant numbers, including units_consumed, arrears, taxes, charges, "
        "current_bill, due-date amounts, and any Bill Check mismatches or missing checks. "
        "For example, explain whether high consumption, large arrears, taxes, or a mismatched "
        "Bill Check could contribute to the high amount. Do not invent values or external rates. "
        "If data is missing, clearly say it is not available. Write a clear, concise English "
        "draft-reply paragraph suitable for a customer. Do not include personal identifiers.\n"
        f"SELECTED_BILL_JSON={json.dumps(selected_bill, ensure_ascii=False, separators=(',', ':'))}\n"
        f"METRICS_JSON={json.dumps(metrics, ensure_ascii=False, separators=(',', ':'))}\n"
        f"BILL_CHECK_JSON={json.dumps(bill_check_results, ensure_ascii=False, separators=(',', ':'))}\n"
        f"QUESTIONS_JSON={json.dumps(question_map, ensure_ascii=False, separators=(',', ':'))}\n"
        "Return one valid JSON object mapping each question_id exactly to a short English answer."
    )

    try:
        response = openai_text_call(prompt, temperature=1, json_response=True)
    except Exception as exc:
        _set_llm_error(f"{exc.__class__.__name__}: {exc}")
        answers = {question_id: fallback.get(question_id, fallback["q12"]) for question_id in question_map}
        return _with_question_aliases(answers)
    if not response:
        _set_llm_error("OpenAI returned an empty response.")
        answers = {question_id: fallback.get(question_id, fallback["q12"]) for question_id in question_map}
        return _with_question_aliases(answers)
    try:
        parsed = json.loads(response)
    except json.JSONDecodeError:
        _set_llm_error("OpenAI returned invalid JSON instead of the requested answer object.")
        return _with_question_aliases(
            {question_id: fallback.get(question_id, fallback["q12"]) for question_id in question_map}
        )
    if not isinstance(parsed, dict):
        _set_llm_error("OpenAI returned valid JSON but not a JSON object.")
        return _with_question_aliases(
            {question_id: fallback.get(question_id, fallback["q12"]) for question_id in question_map}
        )

    answers: dict[str, str] = {}
    for question_id in question_map:
        if _is_off_topic_question(question_map[question_id]):
            answers[question_id] = (
                "I can only help with questions about the selected electricity bill."
            )
            continue
        answer = parsed.get(question_id)
        if isinstance(answer, str) and answer.strip():
            answers[question_id] = answer.strip()
        else:
            answers[question_id] = fallback.get(question_id, fallback["q12"])
    return _with_question_aliases(answers)


def answer_question(value: Any, question: str, question_id: str = "q_custom") -> str:
    return answer_all_questions(value, {question_id: question}).get(question_id, "")


def draft_reply(question: str, answer: str) -> str:
    """Create a short, polite, editable English draft reply."""
    question_text = " ".join(str(question).split()).strip()
    answer_text = " ".join(str(answer).split()).strip()
    if not answer_text:
        answer_text = "This information is not available in the bill data."
    draft = f"Dear Customer,\n\nRegarding your question: {question_text}\n\n{answer_text}\n\nKind regards"
    return draft


generate_draft_reply = draft_reply
precompute_all_metrics = precompute_metrics
compute_metrics = precompute_metrics
compute_bill_metrics = precompute_metrics
batch_answers = answer_all_questions
answer_level2_questions = answer_all_questions
generate_answers = answer_all_questions
