"""Bill extraction, SHA-256 cache lookup, and offline cached fallback."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterable

from dotenv import load_dotenv
from pydantic import ValidationError

from .ocr import OCRError, OCRLine, lines_to_text, ocr_image, ocr_image_raw
from .schemas import (
    Charge,
    ExtractionWrapper,
    HistoryEntry,
    Level1Extraction,
    Tax,
)

load_dotenv()


class ExtractionError(RuntimeError):
    """Raised only when neither cache nor a usable OCR result is available."""


def _source_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def get_cache_dir() -> Path:
    configured = os.getenv("CACHE_DIR", ".cache")
    path = Path(configured)
    if not path.is_absolute():
        path = _source_dir() / path
    return path


def sha256_image(image_path: str | Path | bytes | bytearray | memoryview) -> str:
    digest = hashlib.sha256()
    if isinstance(image_path, (bytes, bytearray, memoryview)):
        digest.update(bytes(image_path))
    else:
        with Path(image_path).open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


# Conventional aliases for small helper callers and tests.
compute_sha256 = sha256_image
hash_image = sha256_image


def _normalize_level1(result: ExtractionWrapper) -> ExtractionWrapper:
    """Normalize extraction-side values to the submission schema."""
    level1 = result.level1
    tariff = level1.tariff.upper().replace(" ", "-") if level1.tariff else None

    sanctioned_load_kw = _normalize_sanctioned_load(level1.sanctioned_load_kw)

    previous = level1.previous_reading
    current = level1.current_reading
    units = level1.units_consumed
    if previous is not None and current is not None:
        raw_diff = round(float(current) - float(previous), 2)
        mf = result.multiplying_factor
        factor = (
            float(mf)
            if isinstance(mf, (int, float))
            and not isinstance(mf, bool)
            and 1 < float(mf) <= 10
            else 1.0
        )
        # If the extracted units already match (current - previous), ignore any stray MF
        if units is not None and raw_diff >= 0 and abs(raw_diff - float(units)) <= 1.0:
            factor = 1.0
        derived_units = round(raw_diff * factor, 2)
        if derived_units >= 0:
            units = int(derived_units) if derived_units.is_integer() else derived_units

    total_charges = level1.total_charges
    total_taxes = level1.total_taxes
    if level1.charges:
        charges = level1.charges
    elif total_charges is not None and abs(float(total_charges)) > 0:
        charges = [Charge(type="energy", amount=total_charges)]
    else:
        charges = []

    if level1.taxes:
        taxes = level1.taxes
    elif total_taxes is not None and abs(float(total_taxes)) > 0:
        taxes = [Tax(type="other_tax", amount=total_taxes)]
    else:
        taxes = []

    arrears = level1.arrears
    raw_arrears = arrears
    if arrears is not None and abs(float(arrears)) < 0.5:
        arrears = None

    payable_within_due_date = level1.payable_within_due_date
    if (
        level1.provider == "LESCO"
        and (raw_arrears is None or abs(float(raw_arrears)) < 0.5)
        and level1.current_bill is not None
        and payable_within_due_date is not None
    ):
        payable_within_due_date = level1.current_bill

    payable_after = level1.payable_after_due_date

    current_bill = level1.current_bill
    if total_charges is not None and total_taxes is not None:
        calculated_bill = round(float(total_charges) + float(total_taxes), 2)
        if abs(calculated_bill) > 0:
            current_bill = (
                int(calculated_bill)
                if calculated_bill.is_integer()
                else calculated_bill
            )

    internal_fpa = dict(result.fpa_details)
    internal_fpa.pop("after_due_amount", None)

    normalized = level1.model_copy(
        update={
            "tariff": tariff,
            "previous_reading": previous,
            "current_reading": current,
            "units_consumed": units,
            "charges": charges,
            "taxes": taxes,
            "arrears": arrears,
            "current_bill": current_bill,
            "sanctioned_load_kw": sanctioned_load_kw,
            "payable_within_due_date": payable_within_due_date,
            "payable_after_due_date": payable_after,
        }
    )
    normalized = Level1Extraction.model_validate(normalized.model_dump(mode="json"))
    return result.model_copy(update={"level1": normalized, "fpa_details": internal_fpa})


def _merge_offline_values(
    result: ExtractionWrapper,
    text: str,
    filename: str,
) -> ExtractionWrapper:
    """Fill missing (None) fields using local regex parsing without overwriting LLM values."""
    local = parse_ocr_text(text, filename).level1
    source = result.level1
    updates: dict[str, object] = {}
    suspicious_stub = (
        local.payable_within_due_date is not None
        and local.payable_within_due_date <= 31
        and local.current_bill is not None
        and local.current_bill > 100
    )

    for field in (
        "previous_reading",
        "current_reading",
        "units_consumed",
    ):
        local_value = getattr(local, field)
        if getattr(source, field) is None and local_value is not None:
            updates[field] = local_value

    sanctioned_source = _normalize_sanctioned_load(source.sanctioned_load_kw)
    if sanctioned_source is None:
        sanctioned_local = _extract_sanctioned_load(str(text).splitlines())
        if sanctioned_local is None:
            sanctioned_local = _normalize_sanctioned_load(local.sanctioned_load_kw)
        if sanctioned_local is not None:
            updates["sanctioned_load_kw"] = sanctioned_local
    elif sanctioned_source != source.sanctioned_load_kw:
        updates["sanctioned_load_kw"] = sanctioned_source

    # Only fill arrears when the LLM returned None, and only if the math checks out
    if source.arrears is None:
        arrears_found, explicit_arrears = _extract_explicit_arrears(text)
        if arrears_found and explicit_arrears is not None:
            current_bill = source.current_bill
            payable = source.payable_within_due_date
            if (
                current_bill is not None
                and payable is not None
                and abs(
                    (float(current_bill) + float(explicit_arrears)) - float(payable)
                )
                <= 2.0
            ):
                updates["arrears"] = explicit_arrears

    if not suspicious_stub:
        for field in (
            "total_charges",
            "total_taxes",
            "current_bill",
            "payable_within_due_date",
            "payable_after_due_date",
        ):
            local_value = getattr(local, field)
            if getattr(source, field) is None and local_value is not None:
                updates[field] = local_value

    for field in ("reading_date", "issue_date", "tariff"):
        local_value = getattr(local, field)
        if getattr(source, field) is None and local_value is not None:
            updates[field] = local_value

    if not updates:
        return result

    merged = source.model_copy(update=updates)
    merged = Level1Extraction.model_validate(merged.model_dump(mode="json"))
    return result.model_copy(update={"level1": merged})


def get_cached_result(image_hash: str) -> ExtractionWrapper | None:
    cache_file = get_cache_dir() / f"{image_hash}.json"
    if not cache_file.exists():
        return None
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
        if "level1" in payload:
            result = ExtractionWrapper.model_validate(payload)
        else:
            result = ExtractionWrapper(level1=Level1Extraction.model_validate(payload))
        result = _normalize_level1(result)
        history = _sanitize_history_entries(
            [entry.model_dump(mode="json") for entry in result.history],
            result.level1,
        )
        usage_history = {
            entry.month: entry.units
            for entry in history
            if entry.units is not None
        }
        return result.model_copy(
            update={"history": history, "usage_history": usage_history}
        )
    except (json.JSONDecodeError, OSError, ValidationError):
        return None


load_cached = get_cached_result


def save_cached_result(image_hash: str, result: ExtractionWrapper) -> Path:
    cache_dir = get_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{image_hash}.json"
    cache_file.write_text(
        json.dumps(
            result.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")
        ),
        encoding="utf-8",
    )
    return cache_file


save_cached = save_cached_result


def _history_needs_fallback(history: Iterable[HistoryEntry]) -> bool:
    entries = list(history)
    if len(entries) < 4:
        return True
    units_count = sum(entry.units is not None for entry in entries)
    return units_count * 2 < len(entries)


def refresh_history_from_image(
    image_path: str | Path,
) -> ExtractionWrapper:
    """Refresh only incomplete history from the actual bill image."""
    path = Path(image_path)
    if not path.is_file():
        raise ExtractionError(f"Bill image not found: {path}")

    image_hash = sha256_image(path)
    result = get_cached_result(image_hash)
    if result is None:
        raise ExtractionError("No cached Level 1 result is available for history refresh")

    if not _history_needs_fallback(result.history):
        return result

    from .llm import VisionLLMError, openai_vision_history_call

    try:
        response_text = openai_vision_history_call(path)
    except VisionLLMError as exc:
        print(f"[history vision fallback failed] {exc}", flush=True)
        return result
    if not response_text:
        return result

    try:
        cleaned = response_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        payload = json.loads(cleaned)
        if isinstance(payload, dict):
            payload = payload.get("history", [])
        if not isinstance(payload, list):
            return result

        history = _sanitize_history_entries(payload, result.level1)
        usage_history = {
            entry.month: entry.units
            for entry in history
            if entry.units is not None
        }
        refreshed = result.model_copy(
            update={"history": history, "usage_history": usage_history}
        )
        save_cached_result(image_hash, refreshed)
        return refreshed
    except (
        json.JSONDecodeError,
        ValidationError,
        VisionLLMError,
    ):
        return result


def _number(text: str) -> float | int | None:
    cleaned = re.sub(r"[^\d.,+\-CRcr/]", "", text)
    cleaned = cleaned.replace(",", "")
    is_credit = bool(re.search(r"(CR|CR\.?|CREDIT)", text, re.IGNORECASE))
    cleaned = cleaned.replace("/", "")
    cleaned = re.sub(r"[CRcr]+$", "", cleaned)
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if is_credit or cleaned.startswith("-"):
        value = -abs(value)
    if value.is_integer():
        return int(value)
    return value


def _amount_at_end(line: str) -> float | int | None:
    match = re.findall(r"-?\d[\d,]*(?:\.\d+)?(?:CR|CREDIT)?", line, re.IGNORECASE)
    if not match:
        return None
    return _number(match[-1])


def _normalize_sanctioned_load(value: float | int | None) -> float | int | None:
    """Validate and normalize sanctioned load in kW without altering valid integers."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0 or number > 1000:
        return None
    return int(number) if number.is_integer() else round(number, 2)


def _sanitize_history_entries(
    history: Iterable[object],
    level1: Level1Extraction,
) -> list[HistoryEntry]:
    """Null obvious history units/bill swaps without guessing replacement values."""
    consumed = level1.units_consumed

    normalized: list[HistoryEntry] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        month = item.get("month")
        if not isinstance(month, str) or not month.strip():
            continue

        units = item.get("units")
        bill_amount = item.get("bill_amount")
        if (
            units is not None
            and isinstance(units, (int, float))
            and not isinstance(units, bool)
            and bill_amount is None
            and isinstance(consumed, (int, float))
            and not isinstance(consumed, bool)
            and abs(float(consumed)) > 0
            and abs(float(units)) >= abs(float(consumed)) * 10
        ):
            units = None

        try:
            normalized.append(HistoryEntry.model_validate({**item, "units": units}))
        except ValidationError:
            continue
    return normalized


def _extract_sanctioned_load(lines: Iterable[str]) -> float | int | None:
    """Extract Sanctioned Load / Load (kW) / SL while preserving decimal OCR."""
    line_list = [str(line).strip() for line in lines if str(line).strip()]
    label_pattern = re.compile(
        r"\b(?:sanctioned?\s*load|san\s*load|load\s*\(?k?w?\)?|(?:^|\W)sl(?:$|\W))",
        re.IGNORECASE,
    )
    for index, line in enumerate(line_list):
        if not label_pattern.search(line):
            continue
        candidates = [line]
        candidates.extend(line_list[index + 1 : index + 3])
        for candidate in candidates:
            spaced = re.search(r"(?<!\d)([0-9])\s+([0-9])(?:\s|$)", candidate)
            if spaced:
                return _normalize_sanctioned_load(
                    float(f"{spaced.group(1)}.{spaced.group(2)}")
                )
            decimal = re.search(r"(?<!\d)([0-9]+(?:\.[0-9]+)?)(?!\d)", candidate)
            if decimal:
                value = _normalize_sanctioned_load(_number(decimal.group(1)))
                if value is not None:
                    return value
    return None


def _extract_explicit_arrears(text: str) -> tuple[bool, float | int | None]:
    """Return (line_found, amount) only for explicit arrears/previous balance lines."""
    lines = [str(line).strip() for line in str(text).splitlines() if str(line).strip()]
    pattern = re.compile(
        r"\b(?:arrears?|previous\s*balance|unpaid\s*dues?|outstanding\s*(?:balance|amount)|"
        r"balance\s*brought\s*forward)\b",
        re.IGNORECASE,
    )
    for line in lines:
        lower = line.lower()
        if not pattern.search(line):
            continue
        if re.search(r"\b(?:fpa|fca|fuel\s*(?:price\s*)?adjustment)\b", lower):
            continue
        amount = _amount_at_end(line)
        if amount is not None:
            return True, 0 if abs(float(amount)) < 0.5 else amount
        if re.search(r"\b(?:zero|nil|none)\b", lower):
            return True, 0
    return False, None


def _date_value(text: str) -> str | None:
    text = text.replace("A0", "AU").replace("0CT", "OCT").replace("120C", "12OC")
    if re.search(
        r"redacted|grey|gray|unreadable|n/?a|not available", text, re.IGNORECASE
    ):
        return None

    months = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }

    numeric = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{2}|\d{4})\b", text)
    if numeric:
        day, month, year = (int(part) for part in numeric.groups())
        if year < 100:
            year += 2000
        try:
            parsed = datetime(year, month, day)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            pass

    iso = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", text)
    if iso:
        year, month, day = (int(part) for part in iso.groups())
        try:
            parsed = datetime(year, month, day)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            pass

    named = re.search(
        r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s\-]*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
        r"[\s\-/,]*(\d{2}|\d{4})(?!\d)",
        text,
        re.IGNORECASE,
    )
    if named:
        day = int(named.group(1))
        month = months[named.group(2).lower()[:3]]
        year = int(named.group(3))
        if year < 100:
            year += 2000
        try:
            parsed = datetime(year, month, day)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def _provider_from_filename(filename: str, text: str = "") -> str:
    filename_upper = str(filename).upper()
    if filename_upper.startswith("KESC"):
        return "KE"
    if filename_upper.startswith("LESCO"):
        return "LESCO"
    if filename_upper.startswith("IESCO"):
        return "IESCO"

    text_upper = text.upper()
    if re.search(r"\b(KESC|KEESCO|K-?ELECTRIC|KE ELECTRIC)\b", text_upper):
        return "KE"
    if "LESCO" in text_upper:
        return "LESCO"
    if "IESCO" in text_upper:
        return "IESCO"
    return "IESCO"


def _label_value(lines: Iterable[str], patterns: tuple[str, ...]) -> str | None:
    for line in lines:
        for pattern in patterns:
            match = re.search(pattern, line, re.IGNORECASE)
            if match:
                return line
    return None


def _same_or_nearby_line(lines: list[str], index: int, distance: int = 3) -> list[str]:
    return lines[index : index + distance]


def _redacted_or_missing(text: str) -> bool:
    return bool(
        re.search(
            r"\bredacted\b|\bgrey(?:ed)?\b|\bgray(?:ed)?\b|\bunreadable\b"
            r"|(?:^|\W)n/?a(?:$|\W)|not\s+available|[-]{2,}",
            text,
            re.IGNORECASE,
        )
    )


def _month_value(text: str) -> str | None:
    text = text.replace("A0", "AU").replace("0CT", "OCT")
    if re.search(
        r"redacted|grey|gray|unreadable|n/?a|not available", text, re.IGNORECASE
    ):
        return None

    months = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }

    iso = re.search(r"\b(20\d{2})[-/](\d{1,2})\b", text)
    if iso:
        year, month = int(iso.group(1)), int(iso.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"

    month_first = re.search(r"\b(\d{1,2})[-/](20\d{2}|\d{2})\b", text)
    if month_first:
        month = int(month_first.group(1))
        year = int(month_first.group(2))
        if year < 100:
            year += 2000
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"

    named = re.search(
        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
        r"[\s,\-/]*(20\d{2}|\d{2})(?!\d)",
        text,
        re.IGNORECASE,
    )
    if named:
        month = months[named.group(1).lower()[:3]]
        year = int(named.group(2))
        if year < 100:
            year += 2000
        return f"{year:04d}-{month:02d}"
    return None


def _extract_usage_history_from_ocr(
    ocr_lines: list[OCRLine],
    raw_lines: list[OCRLine],
    filename: str,
) -> dict[str, float | int]:
    """Extract usage-history rows by month name and OCR column position."""
    month_numbers = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }
    month_pattern = re.compile(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
        r"jun(?:e)?|jul(?:y)?|jut|aug(?:ust)?|sep(?:t(?:ember)?)?|"
        r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|uer)\b",
        re.IGNORECASE,
    )

    table_start: float | None = None
    table_end: float | None = None
    for line in ocr_lines:
        if re.search(
            r"\b(bill\s*history|payment\s*history|usage\s*history|"
            r"consumption\s*history|12[\s-]*month)\b",
            line.text,
            re.IGNORECASE,
        ):
            table_start = sum(point[1] for point in line.box) / 4
            table_end = table_start + 300
            break

    result: dict[str, float | int] = {}
    text = lines_to_text(ocr_lines)
    bill_month_match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
        r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
        r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)[\s\-]*(20\d{2}|\d{2})\b",
        text,
        re.IGNORECASE,
    )
    bill_year: int | None = None
    bill_month_number: int | None = None
    if bill_month_match:
        name = bill_month_match.group(1).lower()[:3]
        bill_month_number = month_numbers.get(name)
        parsed_year = int(bill_month_match.group(2))
        bill_year = parsed_year if parsed_year >= 2000 else 2000 + parsed_year

    def month_year(month_number: int) -> int | None:
        if bill_year is not None and bill_month_number is not None:
            return bill_year - 1 if month_number > bill_month_number else bill_year
        return None

    for month_line in raw_lines:
        month_match = month_pattern.search(month_line.text)
        if not month_match:
            continue
        month_y = sum(point[1] for point in month_line.box) / 4
        month_x = sum(point[0] for point in month_line.box) / 4
        if table_start is not None and month_y < table_start - 10:
            continue
        if table_end is not None and month_y > table_end:
            continue

        month_name = month_match.group(1).lower()[:3]
        if month_name == "jut":
            month_name = "jul"
        if month_name == "uer":
            month_name = "jan"
        month_number = month_numbers.get(month_name)
        if month_number is None:
            continue

        year: int | None = None
        candidates: list[tuple[float, float | int]] = []
        same_row = [
            candidate
            for candidate in raw_lines
            if abs(sum(point[1] for point in candidate.box) / 4 - month_y) <= 14
        ]
        for candidate in same_row:
            candidate_text = candidate.text.strip()
            candidate_x = sum(point[0] for point in candidate.box) / 4
            year_match = re.fullmatch(r"(20\d{2}|\d{2})", candidate_text)
            if year_match:
                if abs(candidate_x - month_x) <= 60:
                    parsed = int(year_match.group(1))
                    year = parsed if parsed >= 2000 else 2000 + parsed
                    break

        if year is None:
            year = month_year(month_number)
        if year is None:
            continue

        for candidate in same_row:
            candidate_text = candidate.text.strip()
            if not re.fullmatch(r"[+-]?\d[\d,]*(?:\.\d+)?", candidate_text):
                continue
            candidate_x = sum(point[0] for point in candidate.box) / 4
            if candidate_x <= month_x + 50:
                continue
            units = _number(candidate_text)
            if units is None or float(units) < 0 or float(units) > 10000:
                continue
            candidates.append((abs(candidate_x - month_x), units))

        if candidates:
            _, units = min(candidates, key=lambda item: item[0])
            result[f"{year:04d}-{month_number:02d}"] = units

    for month_line in ocr_lines:
        month_match = month_pattern.search(month_line.text)
        if not month_match:
            continue
        month_y = sum(point[1] for point in month_line.box) / 4
        if table_start is not None and month_y < table_start - 10:
            continue
        if table_end is not None and month_y > table_end:
            continue

        month_name = month_match.group(1).lower()[:3]
        if month_name == "jut":
            month_name = "jul"
        month_number = month_numbers.get(month_name)
        if month_number is None:
            continue
        year = month_year(month_number)
        if year is None:
            continue

        numbers = [
            _number(number)
            for number in re.findall(r"[+-]?\d[\d,]*(?:\.\d+)?", month_line.text)
        ]
        for units in (number for number in numbers if number is not None):
            if float(units) <= 99:
                continue
            if 0 <= float(units) <= 10000:
                result.setdefault(f"{year:04d}-{month_number:02d}", units)
                break

    return dict(sorted(result.items()))


def _dates_in_context(lines: list[str], start: int, distance: int = 2) -> list[str]:
    values: list[str] = []
    for line in lines[start : start + distance + 1]:
        matches = re.findall(
            r"\b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b"
            r"|(?<!\d)\d{1,2}(?:st|nd|rd|th)?[\s\-]*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
            r"[a-z]*[\s\-/,]*\d{2,4}(?!\d)"
            r"|20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b",
            line,
            re.IGNORECASE,
        )
        for match in matches:
            normalized = _date_value(match)
            if normalized:
                values.append(normalized)
    return values


def _parse_ke(text: str, filename: str = "") -> ExtractionWrapper:
    """Best-effort, conservative local parser; never invents missing values."""
    if isinstance(text, (list, tuple)):
        lines = [
            item.text if hasattr(item, "text") else str(item) for item in text if item
        ]
    else:
        lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    data: dict = {
        "provider": _provider_from_filename(filename),
        "tariff": None,
        "sanctioned_load_kw": None,
        "bill_month": None,
        "reading_date": None,
        "issue_date": None,
        "due_date": None,
        "previous_reading": None,
        "current_reading": None,
        "units_consumed": None,
        "charges": [],
        "total_charges": None,
        "taxes": [],
        "total_taxes": None,
        "current_bill": None,
        "arrears": None,
        "payable_within_due_date": None,
        "payable_after_due_date": None,
    }
    multiplying_factor: float | int | None = None
    history: list[HistoryEntry] = []

    tariff_line = _label_value(lines, (r"\btariff\b",))
    if tariff_line:
        match = re.search(
            r"\b([A-Z]\d+(?:-[A-Z]\d*|-[A-Z])?)\b", tariff_line, re.IGNORECASE
        )
        if not match:
            match = re.search(
                r"\btariff\b\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-]*)",
                tariff_line,
                re.IGNORECASE,
            )
        if not match:
            match = re.search(
                r"\b([A-Za-z]\d+(?:[- ]?[A-Za-z]\d*|[- ]?[A-Za-z])?)\b\s+(?:customer\s*)?tariff\b",
                tariff_line,
                re.IGNORECASE,
            )
        if match and not _redacted_or_missing(match.group(1)):
            data["tariff"] = match.group(1).upper().replace(" ", "-")

    sanctioned_load = _extract_sanctioned_load(lines)
    if sanctioned_load is not None:
        data["sanctioned_load_kw"] = sanctioned_load

    mf_line = _label_value(lines, (r"multiplying\s*factor", r"\bm\.?f\.?\b"))
    if mf_line:
        multiplying_factor = _amount_at_end(mf_line)
    elif data["provider"] == "KE":
        for index, line in enumerate(lines):
            if re.search(
                r"multiplying\s*factor|(?:^|\W)m\.?f\.?(?:$|\W)", line, re.IGNORECASE
            ):
                nearby = "\n".join(_same_or_nearby_line(lines, index, 3))
                if not _redacted_or_missing(nearby):
                    multiplying_factor = _amount_at_end(nearby)
                break

    for index, line in enumerate(lines):
        lower = line.lower()
        context_lines = lines[index : index + 3]
        context = "\n".join(context_lines)

        if re.search(r"bill\s*month|month\s*of\s*bill", lower):
            month = _month_value(context)
            if month:
                data["bill_month"] = month
        if re.search(r"reading\s*date", lower):
            dates = _dates_in_context(lines, index)
            if dates:
                data["reading_date"] = dates[-1]
        if re.search(r"issue\s*date|bill\s*date", lower):
            dates = _dates_in_context(lines, index)
            if dates:
                data["issue_date"] = dates[0]
        if re.search(r"due\s*date|pay\s*by", lower):
            dates = _dates_in_context(lines, index)
            if dates and data["due_date"] is None:
                data["due_date"] = dates[0]

    if data["provider"] == "KE":
        meter_header_index = next(
            (
                index
                for index, line in enumerate(lines)
                if re.search(r"previous\s*reading", line, re.IGNORECASE)
                and re.search(r"current\s*reading", line, re.IGNORECASE)
            ),
            None,
        )
        if meter_header_index is not None:
            for meter_line in lines[meter_header_index + 1 : meter_header_index + 4]:
                if not re.search(r"\benergy\b", meter_line, re.IGNORECASE):
                    continue
                split_match = re.search(r"\benergy\b", meter_line, re.IGNORECASE)
                if split_match:
                    prefix = meter_line[: split_match.start()]
                    suffix = meter_line[split_match.end() :]
                    prefix_numbers = re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", prefix)
                    suffix_numbers = re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", suffix)
                    row_numbers = re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", meter_line)
                    if len(row_numbers) >= 3:
                        candidate = [_number(item) for item in row_numbers[-3:]]
                        if all(value is not None for value in candidate):
                            if (
                                len(candidate) == 3
                                and abs(float(candidate[0])) < 10
                                and 30 <= abs(float(candidate[1])) < 100
                                and abs(float(candidate[2])) > 100
                            ):
                                data["previous_reading"] = candidate[1]
                                data["units_consumed"] = candidate[2]
                                data["current_reading"] = float(candidate[1]) + float(
                                    candidate[2]
                                )
                                if float(data["current_reading"]).is_integer():
                                    data["current_reading"] = int(
                                        data["current_reading"]
                                    )
                                break
                            data["previous_reading"] = candidate[0]
                            data["current_reading"] = candidate[1]
                            data["units_consumed"] = candidate[2]
                            break
                    if len(suffix_numbers) >= 3:
                        data["previous_reading"] = _number(suffix_numbers[-3])
                        data["current_reading"] = _number(suffix_numbers[-2])
                        data["units_consumed"] = _number(suffix_numbers[-1])
                        break
                    if len(prefix_numbers) >= 2:
                        data["previous_reading"] = _number(prefix_numbers[-2])
                        data["current_reading"] = _number(prefix_numbers[-1])
                        if suffix_numbers:
                            numeric_suffix = [
                                value
                                for value in (_number(item) for item in suffix_numbers)
                                if value is not None
                            ]
                            if numeric_suffix:
                                data["units_consumed"] = max(
                                    numeric_suffix,
                                    key=lambda value: abs(float(value)),
                                )
                        break

    for index, line in enumerate(lines):
        charge_total = re.search(
            r"electricity\s*charges\s+(?!for\s+current\s+month\b)([0-9][\d,]*(?:\.\d+)?)",
            line,
            re.IGNORECASE,
        )
        if charge_total:
            data["total_charges"] = _number(charge_total.group(1))

        taxes_total = re.search(
            r"(?:taxes\s+and\s+duties|total\s*tax(?:es)?)[^\d]*([0-9][\d,]*(?:\.\d+)?)",
            line,
            re.IGNORECASE,
        )
        if taxes_total:
            data["total_taxes"] = _number(taxes_total.group(1))

        current_bill = re.search(
            r"([0-9][\d,]*(?:\.\d+)?)\s+current\s*bill(?:\s+amount)?",
            line,
            re.IGNORECASE,
        )
        if current_bill:
            data["current_bill"] = _number(current_bill.group(1))

    for index, line in enumerate(lines):
        lower = line.lower()
        if re.search(r"bill\s*month|month\s*of\s*bill", lower):
            month = _month_value(line)
            if month:
                data["bill_month"] = month
        elif re.search(r"reading\s*date", lower):
            date = _date_value(line)
            if date:
                data["reading_date"] = date
        elif re.search(r"issue\s*date|bill\s*date", lower):
            date = _date_value(line)
            if date:
                data["issue_date"] = date
        elif re.search(
            r"payable\s*(within|before)\s*(due)?|payable\s+by\s+due|amount\s+within",
            lower,
        ):
            data["payable_within_due_date"] = _amount_at_end(line)
        elif re.search(
            r"(?:amount\s+)?payable\s+after(?:\s+due)?|after\s+\d{1,2}[-\s](?:sep|oct|nov|dec|jan|feb|mar|apr|may|jun|jul|aug)",
            lower,
        ):
            amount = _amount_at_end(line)
            if amount is None:
                for context_line in lines[index : index + 4]:
                    amount = _amount_at_end(context_line)
                    if amount is not None:
                        break
            if amount is not None:
                within = data["payable_within_due_date"]
                if within is not None:
                    if float(amount) < float(within):
                        continue
                elif float(amount) < 100:
                    continue
                current = data["payable_after_due_date"]
                data["payable_after_due_date"] = (
                    amount if current is None else max(amount, current)
                )
        elif re.search(r"due\s*date|pay\s*by", lower):
            dates = _dates_in_context(lines, index)
            if dates and data["due_date"] is None:
                data["due_date"] = dates[0]
        elif data["provider"] == "KE" and re.search(
            r"previous\s*(reading|meter)|present\s*(reading|meter)|current\s*(reading|meter)|units\s*(consumed|billed)|kwh\s*(consumed|billed)",
            lower,
        ):
            continue
        elif re.search(r"previous\s*(reading|meter)", lower):
            data["previous_reading"] = _amount_at_end(line)
        elif re.search(r"present\s*(reading|meter)|current\s*(reading|meter)", lower):
            data["current_reading"] = _amount_at_end(line)
        elif re.search(r"units\s*(consumed|billed)|kwh\s*(consumed|billed)", lower):
            data["units_consumed"] = _amount_at_end(line)
        elif (
            re.search(r"current\s*bill|net\s*bill|amount\s*payable", lower)
            and "due" not in lower
        ):
            data["current_bill"] = _amount_at_end(line)
        elif re.search(
            r"\barrears?\b|outstanding\s*(balance|amount)|previous\s*balance|unpaid\s*dues?",
            lower,
        ):
            if not re.search(r"\b(?:fpa|fca|fuel\s*(?:price\s*)?adjustment)\b", lower):
                data["arrears"] = _amount_at_end(line)

    section = "unknown"
    for line in lines:
        lower = line.lower()
        history_match = re.search(
            r"\b(20\d{2})[-/](\d{1,2})\b.*?([+-]?\d[\d,]*(?:\.\d+)?)",
            line,
            re.IGNORECASE,
        )
        if history_match and re.search(
            r"\b(units|kwh|consumption|usage|history)\b", lower
        ):
            month = (
                f"{int(history_match.group(1)):04d}-{int(history_match.group(2)):02d}"
            )
            units = _number(history_match.group(3))
            if units is not None:
                history.append(HistoryEntry(month=month, units=units))
        amount = _amount_at_end(line)
        if amount is None:
            if re.search(r"\b(taxes|tax summary|government levies)\b", lower):
                section = "taxes"
                continue
            if re.search(r"\b(charges|bill details|billing charges)\b", lower):
                section = "charges"
                continue
        if amount is None or amount == 0:
            continue
        if re.search(
            r"bill\s*month|reading\s*date|issue\s*date|due\s*date|previous\s*(reading|meter)|"
            r"present\s*(reading|meter)|current\s*(reading|meter)|units\s*(consumed|billed)|"
            r"current\s*bill|net\s*bill|arrears|outstanding|payable|tariff|sanctioned|multiplying|"
            r"total\s*(charges|tax|amount)|combined\s*tax|electricity\s*charges(?:\s+for\s+current\s+month)?",
            lower,
        ):
            continue

        if re.search(r"\b(gst|general sales tax)\b", lower):
            data["taxes"].append({"type": "gst", "amount": amount})
        elif re.search(r"electricity\s*duty", lower):
            data["taxes"].append({"type": "electricity_duty", "amount": amount})
        elif re.search(r"income\s*tax|withholding\s*tax", lower):
            data["taxes"].append({"type": "income_tax", "amount": amount})
        elif re.search(r"municipal\s*tax", lower):
            data["taxes"].append({"type": "municipal_tax", "amount": amount})
        elif re.search(r"\btax(es)?\b|levy", lower):
            data["taxes"].append({"type": "other_tax", "amount": amount})
        elif re.search(r"quarterly|adjustment", lower):
            if section in ("charges", "unknown"):
                data["charges"].append(
                    {"type": "quarterly_adjustment", "amount": amount}
                )
        elif re.search(r"\bfpa\b|fuel", lower):
            if section in ("charges", "unknown"):
                data["charges"].append({"type": "fpa", "amount": amount})
        elif re.search(r"surcharge|late\s*payment", lower):
            if section in ("charges", "unknown"):
                data["charges"].append({"type": "surcharge", "amount": amount})
        elif re.search(r"meter\s*rent", lower):
            if section in ("charges", "unknown"):
                data["charges"].append({"type": "meter_rent", "amount": amount})
        elif re.search(r"subsidy|credit|rebate", lower):
            if section in ("charges", "unknown"):
                data["charges"].append({"type": "subsidy", "amount": amount})
        elif re.search(r"fixed|service|minimum", lower):
            if section in ("charges", "unknown"):
                data["charges"].append({"type": "fixed", "amount": amount})
        elif re.search(r"energy|unit\s*charge|cost\s*of", lower):
            if section in ("charges", "unknown"):
                data["charges"].append({"type": "energy", "amount": amount})
        elif section == "charges":
            data["charges"].append({"type": "other", "amount": amount})

    for _, line in enumerate(lines):
        lower = line.lower()
        if re.search(r"total\s*(energy|bill|charges)|total\s*amount", lower):
            if "tax" not in lower:
                data["total_charges"] = _amount_at_end(line)
        if re.search(r"total\s*tax|tax\s*total", lower):
            data["total_taxes"] = _amount_at_end(line)
        if re.search(r"combined\s*tax|total\s*government\s*lev", lower):
            data["total_taxes"] = _amount_at_end(line)
            data["taxes"] = []

    if data["provider"] == "KE":
        tax_totals = []
        for tax_line in lines:
            if re.search(r"\btaxes\s+and\s+duties\b", tax_line, re.IGNORECASE):
                if "%" not in tax_line:
                    amounts = re.findall(r"\d[\d,]*(?:\.\d+)?", tax_line)
                    tax_totals.extend(_number(amount) for amount in amounts)
        tax_totals = [amount for amount in tax_totals if amount is not None]
        if tax_totals:
            data["total_taxes"] = max(tax_totals)

        current_bill_totals = []
        for bill_line in lines:
            if re.search(r"\bcurrent\s*bill(?:\s+amount)?\b", bill_line, re.IGNORECASE):
                amounts = re.findall(r"\d[\d,]*(?:\.\d+)?", bill_line)
                current_bill_totals.extend(_number(amount) for amount in amounts)
        current_bill_totals = [
            amount for amount in current_bill_totals if amount is not None
        ]
        if current_bill_totals:
            data["current_bill"] = min(current_bill_totals)

    if data["provider"] == "KE":
        if not data["charges"] and data["total_charges"] is not None:
            data["charges"] = [{"type": "energy", "amount": data["total_charges"]}]
        if not data["taxes"] and data["total_taxes"] is not None:
            data["taxes"] = [{"type": "other_tax", "amount": data["total_taxes"]}]

    level1 = Level1Extraction.model_validate(data)
    return ExtractionWrapper(
        level1=level1, multiplying_factor=multiplying_factor, history=history
    )


def _normalize_distribution_lines(text: str) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [
            item.text if hasattr(item, "text") else str(item) for item in text if item
        ]
    return [line.strip() for line in str(text).splitlines() if line.strip()]


def _context_text(lines: list[str], index: int, distance: int = 3) -> str:
    return "\n".join(lines[max(0, index - distance) : index + distance + 1])


def _parse_distribution_meter(
    lines: list[str],
) -> tuple[float | int | None, float | int | None, float | int | None]:
    for index, line in enumerate(lines):
        if not re.search(r"previous\s*(reading)?", line, re.IGNORECASE):
            continue
        if not re.search(r"(present|current)\s*(reading)?", line, re.IGNORECASE):
            continue
        candidates: list[float | int] = []
        for context_line in lines[index : index + 4]:
            numbers = re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", context_line)
            parsed = [_number(number) for number in numbers]
            parsed = [number for number in parsed if number is not None]
            if len(parsed) >= 2:
                candidates.extend(parsed)
        candidates = [number for number in candidates if abs(float(number)) >= 1]
        if len(candidates) >= 2:
            decimal_candidates: list[float | int] = []
            for context_line in lines[index : index + 4]:
                for match in re.finditer(r"\b\d[\d,]*\.\d+\b", context_line):
                    value = _number(match.group(0))
                    if value is not None and 1 <= abs(float(value)) <= 100000:
                        decimal_candidates.append(value)
            if len(decimal_candidates) >= 2:
                decimal_candidates = sorted(
                    decimal_candidates,
                    key=lambda number: abs(float(number)),
                    reverse=True,
                )
                current = decimal_candidates[0]
                previous = decimal_candidates[1]
                if abs(float(current)) < abs(float(previous)):
                    previous, current = current, previous
                units = abs(float(current) - float(previous))
                if units.is_integer():
                    units = int(units)
                return previous, current, units
            high = sorted(
                (number for number in candidates if 50 <= abs(float(number)) <= 100000),
                key=lambda number: abs(float(number)),
                reverse=True,
            )
            if len(high) >= 2:
                previous = high[1]
                current = high[0]
                if abs(float(current)) < abs(float(previous)):
                    previous, current = current, previous
                units = abs(float(current) - float(previous))
                if units.is_integer():
                    units = int(units)
                return previous, current, units
        break

    for index, line in enumerate(lines):
        if not re.search(
            r"(mf|units).*(previous|present)|(previous|present).*(mf|units)",
            line,
            re.IGNORECASE,
        ):
            continue
        for context_line in lines[index : index + 4]:
            numbers = re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", context_line)
            parsed = [
                number
                for number in (_number(item) for item in numbers)
                if number is not None
            ]
            if len(parsed) >= 2:
                high = sorted(
                    (number for number in parsed if abs(float(number)) >= 50),
                    key=lambda number: abs(float(number)),
                    reverse=True,
                )
                if len(high) >= 2:
                    previous, current = high[1], high[0]
                    if abs(float(current)) < abs(float(previous)):
                        previous, current = current, previous
                    units = abs(float(current) - float(previous))
                    if units.is_integer():
                        units = int(units)
                    return previous, current, units
    return None, None, None


def _parse_distribution_bill(text: str, provider: str) -> ExtractionWrapper:
    lines = _normalize_distribution_lines(text)
    data: dict = {
        "provider": provider,
        "tariff": None,
        "sanctioned_load_kw": None,
        "bill_month": None,
        "reading_date": None,
        "issue_date": None,
        "due_date": None,
        "previous_reading": None,
        "current_reading": None,
        "units_consumed": None,
        "charges": [],
        "total_charges": None,
        "taxes": [],
        "total_taxes": None,
        "current_bill": None,
        "arrears": None,
        "payable_within_due_date": None,
        "payable_after_due_date": None,
    }
    multiplying_factor: float | int | None = None

    for index, line in enumerate(lines):
        context = _context_text(lines, index)

        if re.search(r"\breading\s*date\b", line, re.IGNORECASE) and re.search(
            r"\bissue\s*date\b", line, re.IGNORECASE
        ):
            dates = _dates_in_context(lines, index, 3)
            if len(dates) >= 2:
                if provider == "IESCO":
                    data["issue_date"] = dates[0]
                    data["reading_date"] = dates[1]
                else:
                    data["reading_date"] = dates[0]
                    data["issue_date"] = dates[1]
            continue
        if re.search(r"\bbill\s*month\b", line, re.IGNORECASE):
            month = _month_value(context)
            if month:
                data["bill_month"] = month
        elif re.search(r"\breading\s*date\b", line, re.IGNORECASE):
            dates = _dates_in_context(lines, index, 3)
            if dates:
                data["reading_date"] = dates[0]
        elif re.search(r"\bissue\s*date\b|\bbill\s*date\b", line, re.IGNORECASE):
            dates = _dates_in_context(lines, index, 3)
            if len(dates) >= 2:
                data["issue_date"] = dates[1]
            elif dates:
                data["issue_date"] = dates[0]
        elif re.search(r"\bdue\s*date\b", line, re.IGNORECASE):
            dates = _dates_in_context(lines, index, 3)
            if dates and data["due_date"] is None:
                data["due_date"] = dates[0]

        if re.search(r"\btariff\b|tarif[a-z]*", line, re.IGNORECASE):
            match = re.search(
                r"\b(A-[0-9][A-Z]?\(?[0-9]*\)?|A[0-9]-[A-Z])\b",
                context,
                re.IGNORECASE,
            )
            if match and not _redacted_or_missing(match.group(1)):
                tariff = re.sub(
                    r"^tariff\s*[=: -]*", "", match.group(1), flags=re.IGNORECASE
                )
                tariff = tariff.upper().replace(" ", "-")
                if tariff.startswith("A-") and "(" in tariff and ")" not in tariff:
                    tariff += ")"
                data["tariff"] = tariff

        if re.search(r"\b(payable\s+within|upto|up\s*to)\b", line, re.IGNORECASE):
            amount = _amount_at_end(line)
            if amount is not None:
                data["payable_within_due_date"] = amount
            else:
                for context_line in lines[index : index + 3]:
                    amount = _amount_at_end(context_line)
                    if amount is not None:
                        data["payable_within_due_date"] = amount
                        break
        if re.search(r"\bpayable\s+after\b", line, re.IGNORECASE):
            amounts = []
            for context_line in lines[index : index + 4]:
                amount = _amount_at_end(context_line)
                if amount is not None:
                    amounts.append(amount)
            if amounts:
                data["payable_after_due_date"] = max(
                    amounts, key=lambda value: float(value)
                )

    for index, line in enumerate(lines):
        lower = line.lower()
        if re.search(
            r"sanctioned?\s*load|san\s*load|\bload\s*\(?k?w?\)?|(?:^|\W)sl(?:$|\W)",
            lower,
        ):
            sanctioned_load = _extract_sanctioned_load(lines[index : index + 3])
            if sanctioned_load is not None:
                data["sanctioned_load_kw"] = sanctioned_load
        if re.search(
            r"(?:^|\W)m(?:ultiplying)?\.?\s*f(?:actor)?(?:$|\W)|\bm\.?f\.?\b", lower
        ):
            amount = _amount_at_end(line)
            if amount is not None and abs(float(amount)) <= 10:
                multiplying_factor = amount

    previous, current, units = _parse_distribution_meter(lines)
    data["previous_reading"] = previous
    data["current_reading"] = current
    data["units_consumed"] = units

    net_electricity = None
    total_electricity = None
    tax_amount = None
    for line_index, line in enumerate(lines):
        lower = line.lower()
        if re.search(r"net\s*(?:electricity|eiectricity|electriclty)\s*charges", lower):
            percentage_match = re.search(r"%\s*([0-9][\d,]*(?:\.\d+)?)", line)
            amount = (
                _number(percentage_match.group(1))
                if percentage_match and provider == "LESCO"
                else _amount_at_end(line)
            )
            if amount is not None:
                net_electricity = amount
        if re.search(r"total\s*electricity\s*charges", lower):
            amount = _amount_at_end(line)
            if amount is not None:
                total_electricity = amount
        if re.search(r"cost\s*of\s*electricity", lower):
            amount = _amount_at_end(line)
            if amount is not None:
                total_electricity = amount
        if re.search(r"\btaxes?\b", lower):
            match = re.search(
                r"\btaxes?\b[^%\d]*\d[\d,]*(?:\.\d+)?", line, re.IGNORECASE
            )
            if match:
                amount = _amount_at_end(match.group(0))
                if amount is not None:
                    tax_amount = amount
            percentage_match = re.search(r"%\s*([0-9][\d,]*(?:\.\d+)?)", line)
            if percentage_match:
                tax_amount = _number(percentage_match.group(1))

    charges: list[dict] = []
    energy_amount = (
        net_electricity if net_electricity is not None else total_electricity
    )
    if energy_amount is not None:
        charges.append({"type": "energy", "amount": energy_amount})

    detailed_tax_amounts: list[float | int] = []
    for line in lines:
        lower = line.lower()
        if "gst no" in lower or "g.s.t#" in lower or "s.g.t" in lower:
            continue
        if "payable" in lower or "due date" in lower or "grand total" in lower:
            continue
        if re.search(
            r"(?:^|\W)(gst|income\s*tax|withholding\s*tax|further\s*tax|extra\s*tax|tax\s+on\s+fpa)(?:\W|$)",
            lower,
        ):
            amount = _amount_at_end(line)
            if amount is not None:
                tax_type = (
                    "gst"
                    if re.search(r"\bgst\b", lower)
                    else (
                        "income_tax"
                        if re.search(r"income\s*tax|withholding", lower)
                        else "other_tax"
                    )
                )
                detailed_tax_amounts.append(amount)
                data["taxes"].append({"type": tax_type, "amount": amount})

    if tax_amount is not None:
        if not data["taxes"]:
            data["taxes"].append({"type": "other_tax", "amount": tax_amount})
    elif detailed_tax_amounts:
        data["total_taxes"] = sum(detailed_tax_amounts)

    if charges:
        data["charges"] = charges
        data["total_charges"] = sum(float(item["amount"]) for item in charges)
        if all(float(item["amount"]).is_integer() for item in charges):
            data["total_charges"] = int(data["total_charges"])

    if data["total_taxes"] is None and data["taxes"]:
        data["total_taxes"] = sum(float(item["amount"]) for item in data["taxes"])
        if float(data["total_taxes"]).is_integer():
            data["total_taxes"] = int(data["total_taxes"])

    printed_current_bill_found = False
    for line in lines:
        lower = line.lower()
        if re.search(r"payable|after\s*due|within\s*due", lower):
            continue
        if re.search(r"\bgrand\s*total\b", lower):
            amount = _amount_at_end(line)
            if amount is not None:
                printed_current_bill_found = True
                if data["current_bill"] is None:
                    data["current_bill"] = amount
        if re.search(r"\bcurrent\s*bill\b", lower):
            amount = _amount_at_end(line)
            if amount is not None:
                printed_current_bill_found = True
                data["current_bill"] = amount
        if re.search(
            r"\barrears?\b|outstanding\s*(balance|amount)|previous\s*balance|unpaid\s*dues?",
            lower,
        ) and not re.search(r"\b(?:fpa|fca|fuel\s*(?:price\s*)?adjustment)\b", lower):
            amount = _amount_at_end(line)
            if amount is not None and "total electricity charges" not in lower:
                data["arrears"] = amount

    if (
        not printed_current_bill_found
        and data["total_charges"] is not None
        and data["total_taxes"] is not None
    ):
        total = float(data["total_charges"]) + float(data["total_taxes"])
        data["current_bill"] = int(total) if total.is_integer() else round(total, 2)

    for line in lines:
        if re.search(r"\bgrand\s*total\b", line, re.IGNORECASE):
            amount = _amount_at_end(line)
            if amount is not None:
                if data["payable_within_due_date"] is None:
                    data["payable_within_due_date"] = amount

    level1 = Level1Extraction.model_validate(data)
    return ExtractionWrapper(
        level1=level1,
        multiplying_factor=multiplying_factor,
        history=[],
    )


def _parse_lesco(text: str, filename: str = "") -> ExtractionWrapper:
    lines = _normalize_distribution_lines(text)
    result = _parse_distribution_bill(text, "LESCO")
    level1 = result.level1

    header_end = next(
        (
            index
            for index, line in enumerate(lines)
            if re.search(
                r"\b(bill charges breakdown|bill history|lesco charges)\b",
                line,
                re.IGNORECASE,
            )
        ),
        min(30, len(lines)),
    )
    header = lines[:header_end]
    header_text = "\n".join(header)

    bill_month = _month_value(header_text)
    if bill_month:
        level1.bill_month = bill_month

    if level1.units_consumed is not None:
        units = float(level1.units_consumed)
        if not units.is_integer():
            level1.units_consumed = round(units, 2)

    level1 = Level1Extraction.model_validate(level1.model_dump())
    result.level1 = level1
    return result


def _parse_iesco(text: str, filename: str = "") -> ExtractionWrapper:
    lines = _normalize_distribution_lines(text)
    result = _parse_distribution_bill(text, "IESCO")
    level1 = result.level1

    header_end = next(
        (
            index
            for index, line in enumerate(lines)
            if re.search(
                r"\b(bill charges breakdown|bill history)\b", line, re.IGNORECASE
            )
        ),
        min(30, len(lines)),
    )
    header = lines[:header_end]
    header_text = "\n".join(header)

    bill_month = _month_value(header_text)
    if bill_month:
        level1.bill_month = bill_month

    for index, line in enumerate(header):
        if re.search(r"\b(issue\s*date)\b.*\b(reading\s*date)\b", line, re.IGNORECASE):
            dates = _dates_in_context(header, index, 3)
            if len(dates) >= 2:
                level1.issue_date = dates[0]
                level1.reading_date = dates[1]
            break
        if re.search(r"\b(reading\s*date)\b.*\b(issue\s*date)\b", line, re.IGNORECASE):
            dates = _dates_in_context(header, index, 3)
            if len(dates) >= 2:
                level1.reading_date = dates[0]
                level1.issue_date = dates[1]
            break

    for index, line in enumerate(header):
        if re.search(r"\bdue\s*date\b", line, re.IGNORECASE):
            dates = _dates_in_context(header, index, 3)
            if dates and level1.due_date is None:
                level1.due_date = dates[0]
                break

    if level1.units_consumed is not None:
        units = float(level1.units_consumed)
        if not units.is_integer():
            level1.units_consumed = round(units, 2)

    level1 = Level1Extraction.model_validate(level1.model_dump())
    result.level1 = level1
    return result


def parse_ocr_text(text: str, filename: str = "") -> ExtractionWrapper:
    provider = _provider_from_filename(filename, text)
    if provider == "KE":
        return _normalize_level1(_parse_ke(text, filename))
    if provider == "LESCO":
        return _normalize_level1(_parse_lesco(text, filename))
    return _normalize_level1(_parse_iesco(text, filename))


parse_ocr_lines = parse_ocr_text


def _extract_with_llm(text: str, filename: str) -> ExtractionWrapper | None:
    api_key = (
        os.getenv("OPENAI_API_KEY", "").strip() or os.getenv("API_KEY", "").strip()
    )
    if not api_key:
        return None

    def _passes_sanity_checks(
        level1: Level1Extraction,
        multiplying_factor: float | int | None = None,
    ) -> bool:
        if level1.current_bill is None:
            return False

        if level1.bill_month is None:
            return False

        if (
            level1.previous_reading is not None
            and level1.current_reading is not None
            and level1.units_consumed is not None
        ):
            factor = (
                float(multiplying_factor)
                if isinstance(multiplying_factor, (int, float))
                and not isinstance(multiplying_factor, bool)
                and multiplying_factor > 1
                else 1.0
            )
            expected_units = (level1.current_reading - level1.previous_reading) * factor
            if abs(expected_units - level1.units_consumed) > 5:
                return False

        if (
            level1.total_charges is not None
            and level1.total_taxes is not None
            and level1.current_bill is not None
        ):
            if (
                abs((level1.total_charges + level1.total_taxes) - level1.current_bill)
                > 2
            ):
                return False

        if level1.total_charges is not None and abs(level1.total_charges) > 0:
            c_sum = sum(
                c.amount for c in (level1.charges or []) if c.amount is not None
            )
            if abs(c_sum - level1.total_charges) > 2.0:
                return False

        if level1.total_taxes is not None and abs(level1.total_taxes) > 0:
            t_sum = sum(t.amount for t in (level1.taxes or []) if t.amount is not None)
            if abs(t_sum - level1.total_taxes) > 2.0:
                return False

        if level1.payable_within_due_date is not None:
            payable = level1.payable_within_due_date
            current_bill = level1.current_bill

            if current_bill is not None:
                if (level1.arrears or 0) >= 0 and payable < current_bill * 0.5:
                    return False

                if payable <= 31 and current_bill > 100:
                    return False

            if (
                level1.arrears is not None
                and current_bill is not None
                and abs((current_bill + level1.arrears) - payable) > 5.0
            ):
                return False

        return True

    prompt = f"""
Extract this Pakistani electricity bill as JSON only.
Return keys exactly: provider, tariff, sanctioned_load_kw, bill_month, reading_date, issue_date, due_date,
previous_reading, current_reading, units_consumed, charges, total_charges, taxes, total_taxes, current_bill,
arrears, payable_within_due_date, payable_after_due_date.
Also return internal keys multiplying_factor and history.
Filename: {filename}
Never invent missing or redacted values; use null and [].
KESC_* means provider KE.
Always look for the printed "Sanctioned Load" / "Load (kW)" / "SL" field on KE, LESCO, and IESCO bills:
- Do NOT confuse "Sanctioned Load" with "Connected Load". On KE bills, Connected Load and Sanctioned Load often sit side-by-side in the OCR text (for example "3 3", "2 2", or "8 8"); OCR may merge them into "33", "22", or "88" — extract ONLY the single Sanctioned Load value (for example 3, 2, or 8), NOT 33/22/88 and NOT 3.3/2.2/8.8.
- On IESCO and LESCO bills, ignore nearby reference codes, phase numbers, or dates; extract only the actual load printed next to "LOAD" / "SANCTIONED LOAD".
- Preserve decimal points only when a decimal point is actually printed (for example 3.5 or 1.5). Use null only when no Sanctioned Load / Load / SL field is actually printed.
Arrears & FPA rule:
- "arrears" must come ONLY from an explicit "Arrears", "Previous Balance", "Unpaid Dues", or "Outstanding Balance" line/field. Never put an arrears amount inside "charges" (for example as "surcharge"). If arrears is printed as 0 or blank, return 0 or null. Never derive arrears from FPA, a surcharge, payable amount, due date, or current_bill.
- Always check for a printed "FPA" / "Fuel Price Adjustment" / "FCA" line on IESCO, LESCO, and KE bills. Whenever FPA is non-zero, include it in "charges" with {{"type": "fpa", "amount": <value>}}, and never skip it.
Credits and subsidies are negative. Dates use YYYY-MM-DD (bill_month YYYY-MM).
Double-check bill_month and extract it in YYYY-MM format whenever a billing month/date is visible in the OCR text.
For due_date, check both the top header box and the bottom payment stub. Look for "DUE DATE", "PAY BY",
or the date printed next to "PAYABLE WITHIN DUE DATE". The "DUE DATE" label may share the same OCR line
as "PAYABLE WITHIN DUE DATE"; extract the date anyway and normalize a valid date to YYYY-MM-DD.
Classify charges and taxes by the section printed, preserve duplicate types, skip blank and zero entries.
If total_charges > 0, charges MUST NOT be empty; list every line that makes up total_charges.
If total_taxes > 0, taxes MUST NOT be empty; list every line that makes up total_taxes.
current_bill is this month's bill ONLY, excluding arrears, and should equal total_charges + total_taxes.
payable_within_due_date is the total amount due INCLUDING arrears, equal to current_bill + arrears.
NEVER put a day/date number (for example 26 from a due date) into payable_within_due_date.
Double-check all monetary relationships: current_bill must equal total_charges + total_taxes, and
payable_within_due_date must equal current_bill + arrears (when arrears are present).
Do NOT copy payable_within_due_date into current_bill when arrears is non-zero.
Never treat an individual tax, adjustment, late-payment surcharge, or partial line item as current_bill.
For charges, when component lines are already listed, never include a subtotal or total line
such as "Total Electricity Charges", "Total Charges", or any line whose amount equals total_charges.
Include every small adjustment, credit, rebate, or rounding line in charges and preserve its negative
sign, including CR/CREDIT lines, so that sum(charges) matches total_charges.
For KE bills, scan the entire charges block for ANY small negative credit, adjustment, rebate, or subsidy line,
even under 100 PKR, and include it with its negative sign so sum(charges) matches total_charges exactly.
For table rows with three numbers, especially KE bill charge rows, OCR may scramble the left-to-right
order of Units, Rate, and Amount. Never pick Amount purely by column position. Whenever a charge row
contains three numbers, identify which number is Amount by checking which pair multiplies together to
equal the third: Units × Rate ≈ Amount. For example, if the three numbers are 103.65, 0.5194, and 53.83,
53.83 is Amount because 103.65 × 0.5194 ≈ 53.83; 103.65 is not Amount just because OCR puts it first.
Double-check that the sum of the chosen Amount values from all charge rows equals Electricity Charges
or total_charges.

History extraction is mandatory. Extract every printed 12-month row from the IESCO, LESCO, or KE
12-month consumption/history/bill-history table. Do not stop after two or a few rows.
Return history as a complete JSON array with exactly one object per printed month:
{{"month":"YYYY-MM","units":<numeric units>,"bill_amount":<numeric PKR bill amount or null>}}.
For IESCO/LESCO/KE layouts, bill_amount is the bill amount shown beside that month's units.
Keep units (kWh consumption) and bill_amount (PKR) strictly separate. Never place a monetary bill amount,
payment amount, payable total, or due-date total into units. Never put units into bill_amount unless the
row explicitly prints a bill amount there. If the OCR clearly shows a monetary amount beside a month but
the corresponding units are unreadable, missing, or clearly do not belong to the units column, set units
to null rather than copying the monetary amount. Do not silently replace or guess a swapped value.
If bill_amount is null and a row's units exactly matches a payable-within-due-date or payable-after-due-date
amount while units_consumed is much smaller, that is an obviously invalid units/bill swap: set units to
null instead of retaining the monetary amount. This check is for history only and must never guess or
fabricate a replacement.
Strip commas and currency symbols; never return strings containing commas or PKR.
Preserve the month/year printed on the image. Do not infer, relabel, or shift a month unless that month
is printed in text. If a cell is truly blank/redacted/unreadable, use null for that cell.
Do not use the 12-month table's bar-chart labels or current bill as substitutes for a history month.
OCR text:
{text}
"""
    try:
        from .llm import openai_text_call

        def process_response(response_text: str) -> ExtractionWrapper:
            payload = json.loads(response_text)
            if not isinstance(payload, dict):
                raise TypeError("LLM payload must be a JSON object")

            for key in ("charges", "taxes"):
                value = payload.get(key)
                if isinstance(value, dict):
                    payload[key] = [
                        {"type": str(item_type), "amount": amount}
                        for item_type, amount in value.items()
                        if isinstance(amount, (int, float))
                        and not isinstance(amount, bool)
                    ]

            numeric_fields = (
                "sanctioned_load_kw",
                "total_charges",
                "total_taxes",
                "current_bill",
                "arrears",
                "payable_within_due_date",
                "payable_after_due_date",
            )
            for key in numeric_fields:
                value = payload.get(key)
                if isinstance(value, (dict, list)) or (
                    value is not None
                    and (isinstance(value, bool) or not isinstance(value, (int, float)))
                ):
                    payload[key] = None

            mf = payload.pop("multiplying_factor", None)
            history = payload.pop("history", payload.pop("usage_history", []))
            if isinstance(history, dict):
                history = [
                    {"month": month, "units": units, "bill_amount": None}
                    for month, units in history.items()
                ]

            charges = payload.get("charges")
            if isinstance(charges, list):
                allowed_charge_types = {
                    "energy",
                    "fixed",
                    "fpa",
                    "quarterly_adjustment",
                    "surcharge",
                    "meter_rent",
                    "subsidy",
                    "other",
                }
                for item in charges:
                    if not isinstance(item, dict):
                        continue
                    charge_type = item.get("type")
                    if (
                        isinstance(charge_type, str)
                        and charge_type in allowed_charge_types
                    ):
                        continue
                    label = (
                        charge_type.lower().strip()
                        if isinstance(charge_type, str)
                        else ""
                    )
                    if "fpa" in label or "fuel" in label:
                        item["type"] = "fpa"
                    elif "qtr" in label or "quarterly" in label:
                        item["type"] = "quarterly_adjustment"
                    elif "surcharge" in label or "fc" in label or "tr" in label:
                        item["type"] = "surcharge"
                    elif "fixed" in label:
                        item["type"] = "fixed"
                    elif "meter" in label and "rent" in label:
                        item["type"] = "meter_rent"
                    elif "subsidy" in label:
                        item["type"] = "subsidy"
                    elif "electric" in label or "energy" in label:
                        item["type"] = "energy"
                    else:
                        item["type"] = "other"

            taxes = payload.get("taxes")
            if isinstance(taxes, list):
                allowed_tax_types = {
                    "gst",
                    "electricity_duty",
                    "income_tax",
                    "municipal_tax",
                    "other_tax",
                }
                for item in taxes:
                    if not isinstance(item, dict):
                        continue
                    tax_type = item.get("type")
                    if isinstance(tax_type, str) and tax_type in allowed_tax_types:
                        continue
                    label = (
                        tax_type.lower().strip() if isinstance(tax_type, str) else ""
                    )
                    if "gst" in label or "sales tax" in label:
                        item["type"] = "gst"
                    elif "duty" in label:
                        item["type"] = "electricity_duty"
                    elif "income" in label or "withholding" in label:
                        item["type"] = "income_tax"
                    elif "municipal" in label or "local" in label:
                        item["type"] = "municipal_tax"
                    else:
                        item["type"] = "other_tax"

            level1 = Level1Extraction.model_validate(payload)
            if len(level1.charges) >= 2 and level1.total_charges is not None:
                charges_sum = sum(
                    c.amount for c in level1.charges if c.amount is not None
                )
                if abs(charges_sum - 2 * level1.total_charges) <= 1.0:
                    duplicate_indexes = [
                        index
                        for index, item in enumerate(level1.charges)
                        if item.amount is not None
                        and abs(item.amount - level1.total_charges) <= 1.0
                    ]
                    if len(duplicate_indexes) == 1:
                        duplicate_index = duplicate_indexes[0]
                        duplicate_amount = level1.charges[duplicate_index].amount
                        remaining_sum = charges_sum - duplicate_amount
                        if abs(remaining_sum - level1.total_charges) <= 1.0:
                            level1.charges.pop(duplicate_index)

            if (
                level1.arrears is not None
                and level1.arrears > 0
                and level1.total_charges is not None
                and level1.total_taxes is not None
                and level1.payable_within_due_date is not None
                and level1.current_bill is not None
            ):
                calc_current = round(level1.total_charges + level1.total_taxes, 2)
                if (
                    abs(
                        (calc_current + level1.arrears) - level1.payable_within_due_date
                    )
                    <= 2.0
                    and abs(level1.current_bill - level1.payable_within_due_date) <= 2.0
                ):
                    level1.current_bill = calc_current

            normalized_history = _sanitize_history_entries(history, level1)
            usage_history = {
                entry.month: entry.units
                for entry in normalized_history
                if entry.units is not None
            }
            wrapper = ExtractionWrapper(
                level1=level1,
                multiplying_factor=mf,
                history=normalized_history,
                usage_history=usage_history,
            )
            return _normalize_level1(wrapper)

        low_result: ExtractionWrapper | None = None
        low_error: Exception | None = None
        try:
            response_text = openai_text_call(
                prompt,
                json_response=True,
                reasoning_effort="low",
            )
            if response_text:
                low_result = process_response(response_text)
        except (
            json.JSONDecodeError,
            ValidationError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            low_error = exc

        if low_result is not None and _passes_sanity_checks(
            low_result.level1, low_result.multiplying_factor
        ):
            return low_result

        try:
            response_text = openai_text_call(
                prompt,
                json_response=True,
                reasoning_effort="medium",
            )
            if response_text:
                medium_result = process_response(response_text)
                if medium_result is not None:
                    return medium_result
        except (
            json.JSONDecodeError,
            ValidationError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            if low_error is not None:
                print(
                    f"[_extract_with_llm failed] {type(exc).__name__}: "
                    f"{exc}; low-effort error: {low_error}"
                )
            else:
                print(f"[_extract_with_llm failed] {type(exc).__name__}: {exc}")
            return None

        if low_error is not None:
            print(
                f"[_extract_with_llm failed] {type(low_error).__name__}: "
                f"{low_error}"
            )
        return low_result
    except (
        json.JSONDecodeError,
        ValidationError,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        print(f"[_extract_with_llm failed] {type(exc).__name__}: {exc}")
        return None


def extract_bill_from_ocr(
    text: str,
    filename: str,
    image_hash: str,
    merged_lines: list[OCRLine] | None = None,
    raw_lines: list[OCRLine] | None = None,
) -> ExtractionWrapper:
    """Run LLM/local parsing for already-completed OCR text and persist the result."""
    result = _extract_with_llm(text, filename)
    if result is not None:
        if result.level1.due_date is None:
            fallback = parse_ocr_text(text, filename)
            if fallback.level1.due_date is not None:
                result.level1.due_date = fallback.level1.due_date
    else:
        result = parse_ocr_text(text, filename)

    result = _merge_offline_values(result, text, filename)
    parsed_usage_history = _extract_usage_history_from_ocr(
        merged_lines or [],
        raw_lines or [],
        filename,
    )
    if len(result.usage_history) < 10 and len(parsed_usage_history) > len(
        result.usage_history
    ):
        history = [
            HistoryEntry(month=month, units=units)
            for month, units in sorted(parsed_usage_history.items())
        ]
        result = result.model_copy(
            update={
                "history": history,
                "usage_history": parsed_usage_history,
            }
        )

    history = _sanitize_history_entries(
        [entry.model_dump(mode="json") for entry in result.history],
        result.level1,
    )
    usage_history = {
        entry.month: entry.units
        for entry in history
        if entry.units is not None
    }
    result = result.model_copy(
        update={"history": history, "usage_history": usage_history}
    )
    result = _normalize_level1(result)
    save_cached_result(image_hash, result)
    return result


def extract_bill(
    image_path: str | Path | bytes | bytearray | memoryview,
) -> ExtractionWrapper:
    """Cache-first bill extraction with LLM parsing and offline local-OCR fallback."""
    temp_path: Path | None = None
    if isinstance(image_path, (bytes, bytearray, memoryview)):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as temp:
            temp.write(bytes(image_path))
            temp_path = Path(temp.name)
        path = temp_path
    else:
        path = Path(image_path)
        if not path.is_file():
            raise ExtractionError(f"Bill image not found: {path}")

    image_hash = sha256_image(path)
    cached = get_cached_result(image_hash)
    if cached is not None:
        return refresh_history_from_image(path)

    try:
        lines = ocr_image(path)
        text = lines_to_text(lines)
        merged_lines = lines
        raw_lines = ocr_image_raw(path)
        table_start = next(
            (
                sum(point[1] for point in line.box) / 4
                for line in lines
                if re.search(
                    r"\b(bill\s*history|payment\s*history|usage\s*history|consumption\s*history|12[\s-]*month)\b",
                    line.text,
                    re.IGNORECASE,
                )
            ),
            None,
        )
        if table_start is not None:
            try:
                from .ocr import preprocess_image, get_ocr_engine

                processed = preprocess_image(path)
                crop_top = max(0, int(table_start - 30))
                crop_bottom = min(processed.shape[0], int(table_start + 220))
                crop = processed[crop_top:crop_bottom, :]
                detections, _ = get_ocr_engine()(crop)
                for item in detections or []:
                    box = item[0]
                    extra_box = tuple(
                        (
                            float(point[0]),
                            float(point[1]) + crop_top,
                        )
                        for point in box
                    )
                    if len(extra_box) == 4:
                        raw_lines.append(
                            OCRLine(
                                text=str(item[1]).strip(),
                                box=extra_box,
                                confidence=float(item[2]) if len(item) > 2 else 0.0,
                            )
                        )
            except (OCRError, ImportError, AttributeError):
                pass
    except OCRError as exc:
        raise ExtractionError(str(exc)) from exc

    result = _extract_with_llm(text, path.name)
    if result is not None:
        if result.level1.due_date is None:
            fallback = parse_ocr_text(text, path.name)
            if fallback.level1.due_date is not None:
                result.level1.due_date = fallback.level1.due_date
    else:
        result = parse_ocr_text(text, path.name)

    result = _merge_offline_values(result, text, path.name)
    parsed_usage_history = _extract_usage_history_from_ocr(
        merged_lines,
        raw_lines,
        "",
    )
    if len(result.usage_history) < 10 and len(parsed_usage_history) > len(
        result.usage_history
    ):
        history = [
            HistoryEntry(month=month, units=units)
            for month, units in sorted(parsed_usage_history.items())
        ]
        result = result.model_copy(
            update={
                "history": history,
                "usage_history": parsed_usage_history,
            }
        )

    history = _sanitize_history_entries(
        [entry.model_dump(mode="json") for entry in result.history],
        result.level1,
    )
    usage_history = {
        entry.month: entry.units
        for entry in history
        if entry.units is not None
    }
    result = result.model_copy(
        update={"history": history, "usage_history": usage_history}
    )
    result = _normalize_level1(result)
    save_cached_result(image_hash, result)
    return refresh_history_from_image(path)


extract_level1 = lambda image_path: extract_bill(image_path).level1
extract_bill_image = extract_bill
