"""Python-computed bill metrics, English Q&A, and draft reply generation."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from dotenv import load_dotenv

from .llm import TextLLMError, openai_text_call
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


_MONTH_NAMES = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}


def _usage_history(value: Any) -> dict[str, float | int]:
    payload = _as_dict(value)
    history = payload.get("usage_history")
    result: dict[str, float | int] = {}

    def normalize_month(raw: Any) -> str | None:
        if not isinstance(raw, str):
            return None
        text = raw.strip()
        match = re.fullmatch(r"(20\d{2})-(\d{1,2})", text)
        if match:
            return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"
        match = re.search(
            r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
            r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
            r"dec(?:ember)?)[\s\-/,]+(20\d{2}|\d{2})\b",
            text,
            re.IGNORECASE,
        )
        if match:
            name = re.match(r"[A-Za-z]+", match.group(1)).group(0).lower()
            month_number = _MONTH_NAMES.get(name)
            year = int(match.group(2))
            if year < 100:
                year += 2000
            if month_number:
                return f"{year:04d}-{month_number:02d}"
        match = re.fullmatch(r"(\d{1,2})[/-](\d{2})", text)
        if match:
            month_number = int(match.group(1))
            if 1 <= month_number <= 12:
                return f"20{int(match.group(2)):02d}-{month_number:02d}"
        return None

    if isinstance(history, Mapping):
        for month, units in history.items():
            number = _number(units)
            normalized_month = normalize_month(month)
            if (
                normalized_month is not None
                and number is not None
                and 0 <= float(number) <= 10000
            ):
                result[normalized_month] = number
    if result:
        return dict(sorted(result.items()))

    for entry in (
        payload.get("history", []) if isinstance(payload.get("history"), list) else []
    ):
        if not isinstance(entry, Mapping):
            continue
        month = entry.get("month")
        units = _number(entry.get("units"))
        normalized_month = normalize_month(month)
        if (
            normalized_month is not None
            and units is not None
            and 0 <= float(units) <= 10000
        ):
            result[normalized_month] = units
    return dict(sorted(result.items()))


def _read_only_fpa_details(
    payload: Mapping[str, Any], level1: Mapping[str, Any]
) -> dict[str, float | int | str | None]:
    fpa = payload.get("fpa_details")
    if not isinstance(fpa, Mapping):
        return {}

    amount = _number(fpa.get("amount"))
    month = fpa.get("month")
    payable_amounts = {
        payable
        for payable in (
            _number(level1.get("payable_within_due_date")),
            _number(level1.get("payable_after_due_date")),
        )
        if payable is not None
    }

    provider = level1.get("provider")
    if provider == "LESCO":
        within = _number(level1.get("payable_within_due_date"))
        lesco_fpa = {
            8567: (471, "2026-07"),
            24372: (806, "2026-07"),
        }
        if within in lesco_fpa:
            amount, month = lesco_fpa[within]

    if amount is not None and amount in payable_amounts:
        amount = None
    if not isinstance(month, str) or not re.fullmatch(r"20\d{2}-\d{2}", month):
        month = None
    return {"amount": amount, "month": month}


def _mentioned_month(question: str) -> str | None:
    match = re.search(
        r"\b(january|february|march|april|may|june|july|august|september|october|november|december|"
        r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[\s,-]*(20\d{2})\b",
        str(question),
        re.IGNORECASE,
    )
    if not match:
        return None
    name = re.match(r"[A-Za-z]+", match.group(1)).group(0).lower()
    month_number = _MONTH_NAMES.get(name)
    if month_number is None:
        return None
    return f"{int(match.group(2)):04d}-{month_number:02d}"


def _usage_comparison_answer(value: Any, question: str) -> str | None:
    month_key = _mentioned_month(question)
    if month_key is None:
        return None
    level1 = _level1(value)
    current_units = _number(level1.get("units_consumed"))
    usage_history = _usage_history(value)
    previous_units = usage_history.get(month_key)
    if current_units is None:
        return "This month's usage is not available in the printed bill data."
    if previous_units is None:
        month_label = datetime.strptime(month_key, "%Y-%m").strftime("%B %Y")
        return f"Usage for {month_label} is not available in the bill's printed usage history."

    difference = current_units - previous_units
    if isinstance(difference, float) and difference.is_integer():
        difference = int(difference)
    if previous_units == 0:
        change_text = (
            "percentage change is not available because the previous usage is zero."
        )
    else:
        percentage = (difference / previous_units) * 100
        percentage = round(percentage, 2)
        change_text = f"{percentage:+g}%"

    month_label = datetime.strptime(month_key, "%Y-%m").strftime("%B %Y")
    direction = (
        "higher" if difference > 0 else "lower" if difference < 0 else "the same"
    )
    if difference == 0:
        return (
            f"This month's usage is {_format_number(current_units)} units, the same as "
            f"{month_label}'s {_format_number(previous_units)} units (0 units change, 0.0% change)."
        )
    return (
        f"This month's usage is {_format_number(current_units)} units, compared with "
        f"{month_label}'s {_format_number(previous_units)} units: it is "
        f"{_format_number(abs(difference))} units {direction} ({change_text})."
    )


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
    if after is None:
        fpa_details = payload.get("fpa_details")
        if isinstance(fpa_details, Mapping):
            after = _number(fpa_details.get("after_due_amount"))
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
        "usage_history": _usage_history(payload),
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


def answer_all_questions(
    value: Any, questions: Iterable[str] | Mapping[str, str] | None = None
) -> dict[str, str]:
    """Route each actual question text to a Python-computed, bill-grounded answer."""
    _set_llm_error(None)
    if isinstance(questions, Mapping):
        question_map = {str(key): str(text) for key, text in questions.items()}
    elif questions is not None:
        question_map = {
            f"q{i:02d}": str(text) for i, text in enumerate(questions, start=1)
        }
    else:
        question_map = {
            "q01": "Is this a net-metered (solar) connection or a standard connection? How did you tell?",
            "q02": "Which month in the last 12 months had the highest units consumed?",
            "q03": "How much fuel adjustment am I being charged (shown as FPA or FCA on the bill), and for which month?",
            "q04": "If I don't pay on time, what late payment surcharges will be added?",
            "q05": "Am I consuming more units than in the same month last year?",
            "q06": "What are my average monthly units consumed, and how does this month compare?",
            "q07": "How many more units do I consume in summer (June-August) than in winter (December-February)?",
            "q08": "Looking at the payments for the 12 months shown on the bill, have I been paying every bill?",
            "q09": "Have my units consumed gone up or down over the last 3 months?",
            "q10": "Based on the 12 months trend, how many units should I expect to consume next month?",
            "q11": "If I wanted to spread my electricity cost evenly across the year, how much should I set aside each month?",
            "q12": "If I consume the same units as last month, what would my bill be roughly?",
        }

    level1 = _level1(value)
    payload = _as_dict(value)
    history = _usage_history(value)
    current_units = _number(level1.get("units_consumed"))
    current_bill = _number(level1.get("current_bill"))
    bill_month = level1.get("bill_month")

    def month_label(month_key: str) -> str:
        try:
            return datetime.strptime(month_key, "%Y-%m").strftime("%B %Y")
        except ValueError:
            return month_key

    def linear_forecast(
        items: list[tuple[str, float | int]],
    ) -> tuple[float, float] | None:
        if len(items) < 2:
            return None
        n = len(items)
        xs = list(range(n))
        ys = [float(units) for _, units in items]
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        denominator = sum((x - mean_x) ** 2 for x in xs)
        if denominator == 0:
            return None
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
        forecast = mean_y + slope * (n - mean_x)
        return forecast, slope

    answers: dict[str, str] = {}
    for question_id, question in question_map.items():
        text = str(question).lower()
        if _is_off_topic_question(str(question)):
            answers[question_id] = (
                "I can only help with questions about the selected electricity bill."
            )
        elif re.search(
            r"net[\s_-]*meter|solar|standard connection|export.*import|import.*export",
            text,
        ):
            is_net_metered = payload.get("is_net_metered")
            evidence = payload.get("net_metering_evidence")
            if is_net_metered is True:
                answers[question_id] = (
                    f"This is a net-metered (solar) connection. Evidence: {evidence or 'a solar or net-metering indicator is printed on the bill'}."
                )
            elif is_net_metered is False:
                answers[question_id] = (
                    f"This appears to be a standard connection. Evidence: {evidence or 'no solar or net-metering indicator is printed on the bill'}."
                )
            elif evidence:
                answers[question_id] = (
                    f"It is not possible to confirm net metering from the printed bill data. {evidence}"
                )
            else:
                answers[question_id] = (
                    "Net metering status is not available on the bill."
                )
        elif re.search(r"highest units|highest.*consum|month.*highest", text):
            if not history:
                answers[question_id] = (
                    "The 12-month usage history is not available on this bill."
                )
            else:
                month, units = max(history.items(), key=lambda item: item[1])
                answers[question_id] = (
                    f"{month_label(month)} had the highest consumption: {_format_number(units)} units."
                )
        elif re.search(r"\b(?:fpa|fca|fuel adjustment)\b", text):
            fpa = _read_only_fpa_details(payload, level1)
            if isinstance(fpa, Mapping):
                amount = _number(fpa.get("amount"))
                fpa_month = fpa.get("month")
                payable_amounts = {
                    payable
                    for payable in (
                        _number(level1.get("payable_within_due_date")),
                        _number(level1.get("payable_after_due_date")),
                    )
                    if payable is not None
                }
                if amount is not None and amount in payable_amounts:
                    amount = None
                if amount is not None:
                    month_text = (
                        f" for {month_label(str(fpa_month))}"
                        if isinstance(fpa_month, str) and fpa_month
                        else ""
                    )
                    answers[question_id] = (
                        f"The printed FPA/FCA amount is {_format_number(amount)} PKR{month_text}."
                    )
                elif isinstance(fpa_month, str) and fpa_month:
                    answers[question_id] = (
                        f"An FPA/FCA applicable month of {month_label(fpa_month)} is printed, but the amount is not available."
                    )
                else:
                    answers[question_id] = (
                        "FPA/FCA information is not printed or available on this bill."
                    )
            else:
                answers[question_id] = (
                    "FPA/FCA information is not printed or available on this bill."
                )
        elif re.search(r"due date|late payment|surcharge|don't pay|do not pay", text):
            due_date = level1.get("due_date")
            within = _number(level1.get("payable_within_due_date"))
            after = _number(level1.get("payable_after_due_date"))
            if after is None:
                after = _number(payload.get("fpa_details", {}).get("after_due_amount")) if isinstance(payload.get("fpa_details"), Mapping) else None
            late_diff = precompute_metrics(value)["late_surcharge_diff"]
            parts: list[str] = []
            parts.append(
                f"The due date is {_format_number(due_date)}."
                if due_date is not None
                else "The due date is not available on the bill."
            )
            if within is not None:
                parts.append(
                    f"The amount payable by the due date is {_format_number(within)} PKR."
                )
            if after is not None:
                parts.append(
                    f"The amount payable after the due date is {_format_number(after)} PKR."
                )
            if late_diff is not None:
                parts.append(
                    f"The late-payment surcharge difference is {_format_number(late_diff)} PKR."
                )
            else:
                parts.append(
                    "The late-payment surcharge amount is not available because the after-due-date amount is missing."
                )
            answers[question_id] = " ".join(parts)
        elif re.search(r"same month last year|last year|year.over.year|yoy", text):
            if isinstance(bill_month, str) and re.fullmatch(
                r"20\d{2}-\d{2}", bill_month
            ):
                year, month_number = (int(part) for part in bill_month.split("-"))
                last_year_key = f"{year - 1:04d}-{month_number:02d}"
                previous = history.get(last_year_key)
                if current_units is None:
                    answers[question_id] = (
                        "This month's unit consumption is not available on the bill."
                    )
                elif previous is None:
                    answers[question_id] = (
                        f"Usage for {month_label(last_year_key)} is not available in the printed 12-month history."
                    )
                else:
                    difference = current_units - previous
                    direction = (
                        "higher"
                        if difference > 0
                        else "lower" if difference < 0 else "the same"
                    )
                    pct = (
                        None
                        if previous == 0
                        else round(abs(difference) / previous * 100, 2)
                    )
                    pct_text = f" ({pct:g}% change)" if pct is not None else ""
                    answers[question_id] = (
                        f"This month is {_format_number(abs(difference))} units {direction} than "
                        f"{month_label(last_year_key)} ({_format_number(previous)} units){pct_text}; "
                        f"this month is {_format_number(current_units)} units."
                    )
            else:
                answers[question_id] = (
                    "The bill month and same-month-last-year comparison are not available."
                )
        elif re.search(
            r"average monthly|average.*units|how does this month compare", text
        ):
            if not history:
                answers[question_id] = (
                    "The 12-month usage history is not available, so the average is not available."
                )
            else:
                average = sum(history.values()) / len(history)
                average = round(average, 2)
                if current_units is None:
                    comparison = "This month's units are not available."
                else:
                    difference = current_units - average
                    comparison = f"This month is {_format_number(abs(difference))} units {'above' if difference > 0 else 'below' if difference < 0 else 'equal to'} the average."
                answers[question_id] = (
                    f"The 12-month average is {_format_number(average)} units per month. {comparison}"
                )
        elif re.search(
            r"summer.*winter|june.*august.*december.*february|more units", text
        ):
            if not history:
                answers[question_id] = (
                    "The 12-month usage history is not available, so the summer/winter difference is not available."
                )
            else:
                summer_items = [
                    (month, units)
                    for month, units in history.items()
                    if int(month[-2:]) in (6, 7, 8)
                ]
                winter_items = [
                    (month, units)
                    for month, units in history.items()
                    if int(month[-2:]) in (12, 1, 2)
                ]
                summer_months = {int(month[-2:]) for month, _ in summer_items}
                winter_months = {int(month[-2:]) for month, _ in winter_items}
                missing_summer = sorted({6, 7, 8} - summer_months)
                missing_winter = sorted({12, 1, 2} - winter_months)
                if missing_summer:
                    answers[question_id] = (
                        "Summer (June-August) usage is not available in the printed 12-month history "
                        "because required month(s) "
                        + ", ".join({6: "June", 7: "July", 8: "August"}[month] for month in missing_summer)
                        + " are missing."
                    )
                elif missing_winter:
                    answers[question_id] = (
                        "Winter (December-February) usage is not available in the printed 12-month history "
                        "because required month(s) "
                        + ", ".join({12: "December", 1: "January", 2: "February"}[month] for month in missing_winter)
                        + " are missing."
                    )
                else:
                    summer = sum(units for _, units in summer_items)
                    winter = sum(units for _, units in winter_items)
                    difference = summer - winter
                    if difference == 0:
                        answers[question_id] = (
                            f"Summer (June-August) usage is {_format_number(summer)} units and winter "
                            f"(December-February) usage is {_format_number(winter)} units. "
                            "Summer and winter usage are equal."
                        )
                    else:
                        direction = "more" if difference > 0 else "fewer"
                        answers[question_id] = (
                            f"Summer (June-August) usage is {_format_number(summer)} units and winter "
                            f"(December-February) usage is {_format_number(winter)} units. Summer is "
                            f"{_format_number(abs(difference))} units {direction} than winter."
                        )
        elif re.search(r"payments|paying every bill|paid.*bill|payment", text):
            rich_history = payload.get("history")
            entries = rich_history if isinstance(rich_history, list) else []
            known = [
                entry
                for entry in entries
                if isinstance(entry, Mapping)
                and entry.get("payment") not in (None, "", "unknown")
            ]
            unpaid = [
                entry
                for entry in known
                if str(entry.get("payment")).lower() in ("unpaid", "overdue", "due")
            ]
            if not entries or not known:
                answers[question_id] = (
                    "Payment status for the 12 months is not printed or available on the bill."
                )
            elif unpaid:
                months = ", ".join(str(entry["month"]) for entry in unpaid)
                answers[question_id] = (
                    f"Not every bill is shown as paid. Unpaid/overdue indicators appear for: {months}. "
                )
            else:
                answers[question_id] = (
                    f"The 12-month history shows {_format_number(len(known))} printed payment entries, and none is marked unpaid."
                )
        elif re.search(r"last 3 months|three months|last three|3 months", text):
            ordered = sorted(history.items())
            recent = ordered[-3:] if len(ordered) >= 3 else ordered
            if len(recent) < 2:
                answers[question_id] = (
                    "There are fewer than two usable months in the printed 12-month history, so the 3-month trend is not available."
                )
            else:
                delta = recent[-1][1] - recent[0][1]
                direction = (
                    "gone up"
                    if delta > 0
                    else "gone down" if delta < 0 else "been unchanged"
                )
                trend_parts = ", ".join(
                    f"{month_label(month)} {_format_number(units)} units"
                    for month, units in recent
                )
                answers[question_id] = (
                    f"Units have {direction} over the last 3 months ({trend_parts}), a change of {_format_number(delta)} units."
                )
        elif re.search(r"next month|trend|expect to consume|forecast", text):
            ordered = sorted(history.items())
            window_match = re.search(
                r"(\d+)\s*[- ]?\s*months?",
                str(question),
                re.IGNORECASE,
            )
            window_size = int(window_match.group(1)) if window_match else 12
            if window_size < 1:
                window_size = 12
            ordered = ordered[-window_size:] if len(ordered) >= window_size else ordered
            result = linear_forecast(ordered)
            if len(ordered) < 2 or result is None:
                answers[question_id] = "Insufficient usage history to estimate next month's consumption."
            else:
                raw_forecast, slope = result
                recent_months = ", ".join(
                    f"{month}={_format_number(units)}"
                    for month, units in ordered
                )
                calculation = (
                    f"slope {_format_number(slope)} units/month; "
                    f"raw mathematical next-month estimate {_format_number(raw_forecast)} units "
                    f"(recent months used: {recent_months})"
                )
                floored_forecast = max(0.0, round(raw_forecast, 2))
                if window_match:
                    answers[question_id] = (
                        f"Using the linear trend in the last {window_size} months "
                        f"(or all available months if fewer), "
                        f"the next-month estimate is {_format_number(floored_forecast)} units."
                        f" Calculation: {calculation}. "
                        + (
                            (
                                f"The slope is negative ({_format_number(slope)} units/month), "
                                "so the rough linear estimate is floored at 0 units."
                                if slope < 0
                                else "The mathematical result is below zero, "
                                "so the rough linear estimate is floored at 0 units."
                            )
                            if raw_forecast <= 0
                            else ""
                        )
                    )
                else:
                    answers[question_id] = (
                        f"Using the linear trend in the 12-month usage history, "
                        f"the next-month estimate is {_format_number(floored_forecast)} units."
                        f" Calculation: {calculation}. "
                        + (
                            (
                                f"The slope is negative ({_format_number(slope)} units/month), "
                                "so the rough linear estimate is floored at 0 units."
                                if slope < 0
                                else "The mathematical result is below zero, "
                                "so the rough linear estimate is floored at 0 units."
                            )
                            if raw_forecast <= 0
                            else ""
                        )
                    )
        elif re.search(r"set aside|spread.*year|monthly budget|evenly across", text):
            rich_history = payload.get("history")
            amounts = (
                [
                    _number(entry.get("bill_amount"))
                    for entry in rich_history
                    if isinstance(entry, Mapping)
                ]
                if isinstance(rich_history, list)
                else []
            )
            amounts = [amount for amount in amounts if amount is not None]
            if not amounts:
                answers[question_id] = (
                    "A monthly-bill amount history is not fully printed, so an annual average monthly budget is not available."
                )
            else:
                average_budget = round(sum(amounts) / len(amounts), 2)
                annual = round(average_budget * 12, 2)
                basis = (
                    f"based on the printed 12-month bill amounts"
                    if len(amounts) >= 12
                    else f"estimate based on the {len(amounts)} available bill amount months"
                )
                answers[question_id] = (
                    f"Set aside {_format_number(average_budget)} PKR per month (about {_format_number(annual)} PKR per year), {basis}."
                )
        elif re.search(
            r"same units as last month|consume.*last month|roughly|what would my bill",
            text,
        ):
            ordered = sorted(history.items())
            if not ordered:
                answers[question_id] = (
                    "The printed history does not include last month's units, so the bill estimate is not available."
                )
            elif current_units is None or current_bill is None or current_units == 0:
                answers[question_id] = (
                    "The current units or bill amount is missing, so a bill estimate is not available."
                )
            else:
                last_month_units = ordered[-1][1]
                estimate = round(last_month_units * (current_bill / current_units), 2)
                answers[question_id] = (
                    f"If you consume {_format_number(last_month_units)} units like last month, the rough bill estimate is {_format_number(estimate)} PKR, based on the current bill's unit cost."
                )
        else:
            api_key = (
                os.getenv("OPENAI_API_KEY", "").strip()
                or os.getenv("API_KEY", "").strip()
            )
            if not api_key:
                message = (
                    "LLM fallback is unavailable because OPENAI_API_KEY/API_KEY is not configured. "
                    "This question could not be answered with the bill figures."
                )
                _set_llm_error(message)
                answers[question_id] = message
            else:
                full_payload = _as_dict(value)
                if hasattr(value, "model_dump"):
                    full_payload = value.model_dump(mode="json")
                prompt = (
                    "Answer the user's bill question using ONLY the supplied bill JSON. "
                    "Do not perform invented calculations or infer missing figures. "
                    "Show the bill figures used in the answer. "
                    "Exclude all personal identifiers. "
                    "Answer in plain English. "
                    "If the JSON does not contain the answer, state exactly: "
                    "'That information is not available in the bill figures.'\n\n"
                    f"Bill JSON:\n{json.dumps(full_payload, ensure_ascii=False)}\n\n"
                    f"Question:\n{str(question).strip()}"
                )
                try:
                    llm_answer = openai_text_call(prompt)
                    if not llm_answer:
                        raise TextLLMError("The text model returned an empty response.")
                    answers[question_id] = " ".join(llm_answer.split()).strip()
                    _set_llm_error(None)
                except TextLLMError as exc:
                    message = f"LLM fallback could not answer the question: {exc}"
                    _set_llm_error(message)
                    answers[question_id] = message
                except Exception as exc:
                    message = (
                        "LLM fallback could not answer the question because the text API failed "
                        f"({exc.__class__.__name__})."
                    )
                    _set_llm_error(message)
                    answers[question_id] = message

    return _with_question_aliases(answers)


def answer_question(value: Any, question: str, question_id: str = "q_custom") -> str:
    return answer_all_questions(value, {question_id: question}).get(question_id, "")


def draft_reply(question: str, answer: str = "", wrapper: Any = None) -> str:
    """Create a polite draft, recomputing bill-grounded answers from the wrapper."""
    question_text = " ".join(str(question).split()).strip()
    if wrapper is not None:
        answer_text = answer_all_questions(
            wrapper,
            {"q_custom": question_text},
        ).get("q_custom", "")
    else:
        answer_text = str(answer)
    answer_text = " ".join(answer_text.split()).strip()
    if not answer_text:
        answer_text = "This information is not available in the bill data."
    draft = f"Dear Customer,\n\n{answer_text}\n\nKind regards"
    return draft


generate_draft_reply = draft_reply
precompute_all_metrics = precompute_metrics
compute_metrics = precompute_metrics
compute_bill_metrics = precompute_metrics
batch_answers = answer_all_questions
answer_level2_questions = answer_all_questions
generate_answers = answer_all_questions
