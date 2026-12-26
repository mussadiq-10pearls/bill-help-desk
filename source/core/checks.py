"""Pure-Python Bill Check calculations and case-status determination."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping


TOLERANCE = 1.0
NEUTRAL_WORDING = "Please review—possible misread or unlisted line"


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return deepcopy(dict(value))
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "dict"):
        return value.dict()
    return {}


def _level1(value: Any) -> dict[str, Any]:
    payload = _as_dict(value)
    nested = payload.get("level1")
    if isinstance(nested, (Mapping, list)) or hasattr(nested, "model_dump"):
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


def _line_items(value: Any, key: str) -> list[Any]:
    payload = _level1(value)
    items = payload.get(key)
    if not isinstance(items, list):
        return []
    return items


def _sum_items(items: list[Any]) -> float | int:
    total: float = 0.0
    for item in items:
        amount = _number(item.get("amount") if isinstance(item, Mapping) else None)
        if amount is not None:
            total += amount
    return int(total) if total.is_integer() else total


def _check(
    name: str,
    calculated: float | int | None,
    compared: float | int | None,
    *,
    missing_reason: str | None = None,
) -> dict[str, Any]:
    if calculated is None or compared is None:
        reason = missing_reason or f"Missing value required to check {name.lower()}."
        return {
            "status": "Can't check",
            "calculated": calculated,
            "compared": compared,
            "tolerance": TOLERANCE,
            "reason": reason,
            "wording": "No value was changed.",
        }

    matches = abs(calculated - compared) <= TOLERANCE
    return {
        "status": "Match" if matches else "Doesn't match",
        "calculated": calculated,
        "compared": compared,
        "tolerance": TOLERANCE,
        "reason": None if matches else NEUTRAL_WORDING,
        "wording": "Values are within the allowed tolerance." if matches else NEUTRAL_WORDING,
    }


def bill_check(value: Any) -> dict[str, Any]:
    """Run the four Bill Checks without changing the supplied bill data."""
    payload = _as_dict(value)
    level1 = _level1(value)

    previous_reading = _number(level1.get("previous_reading"))
    current_reading = _number(level1.get("current_reading"))
    units_consumed = _number(level1.get("units_consumed"))

    multiplying_factor: float | int | None = None
    if "multiplying_factor" in payload:
        multiplying_factor = _number(payload.get("multiplying_factor"))
    if multiplying_factor is None:
        multiplying_factor = 1

    units_calculated: float | int | None = None
    units_missing: list[str] = []
    if previous_reading is None:
        units_missing.append("previous reading")
    if current_reading is None:
        units_missing.append("current reading")
    if units_consumed is None:
        units_missing.append("units consumed")
    if not units_missing:
        units_calculated = (current_reading - previous_reading) * multiplying_factor
        if isinstance(units_calculated, float) and units_calculated.is_integer():
            units_calculated = int(units_calculated)
    units_reason = (
        "Missing " + ", ".join(units_missing) + "."
        if units_missing
        else None
    )
    units = _check(
        "Units",
        units_calculated,
        units_consumed,
        missing_reason=units_reason,
    )

    charges_sum = _sum_items(_line_items(value, "charges"))
    total_charges = _number(level1.get("total_charges"))
    charges_missing = "No printable charge total." if total_charges is None else None
    charges = _check(
        "Charges",
        charges_sum,
        total_charges,
        missing_reason=charges_missing,
    )

    taxes_sum = _sum_items(_line_items(value, "taxes"))
    total_taxes = _number(level1.get("total_taxes"))
    taxes_missing = "No printable tax total." if total_taxes is None else None
    taxes = _check(
        "Taxes",
        taxes_sum,
        total_taxes,
        missing_reason=taxes_missing,
    )

    current_bill = _number(level1.get("current_bill"))
    bill_calculated: float | int | None = None
    bill_missing: list[str] = []
    if total_charges is None:
        bill_missing.append("total charges")
    if total_taxes is None:
        bill_missing.append("total taxes")
    if current_bill is None:
        bill_missing.append("current bill")
    if not bill_missing:
        bill_calculated = total_charges + total_taxes
    bill_reason = (
        "Missing " + ", ".join(bill_missing) + "."
        if bill_missing
        else None
    )
    current = _check(
        "Current bill",
        bill_calculated,
        current_bill,
        missing_reason=bill_reason,
    )

    checks = {
        "units": units,
        "charges": charges,
        "taxes": taxes,
        "current_bill": current,
    }
    needs_review = any(
        check["status"] == "Doesn't match" or
        (level1.get("due_date") is None) or
        (level1.get("payable_within_due_date") is None)
        for check in checks.values()
    )
    status = "Needs review" if needs_review else "Ready"

    return {
        "checks": checks,
        "status": status,
        "case_status": status,
        "units": units,
        "charges": charges,
        "taxes": taxes,
        "current_bill": current,
    }


run_bill_check = bill_check
calculate_bill_checks = bill_check
run_checks = bill_check
check_bill = bill_check


def case_status(value: Any) -> str:
    return bill_check(value)["case_status"]


get_case_status = case_status
