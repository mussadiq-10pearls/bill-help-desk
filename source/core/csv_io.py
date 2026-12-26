"""Strict UTF-8 CSV reading and writing helpers."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterable, Mapping, Any


def read_csv(path: str | Path) -> tuple[list[str], list[dict[str, str]]]:
    """Read a CSV while preserving its exact header names and row order."""
    csv_path = Path(path)
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"CSV has no header: {csv_path}")
        fieldnames = list(reader.fieldnames)
        rows = [
            {name: row.get(name, "") for name in fieldnames}
            for row in reader
        ]
    return fieldnames, rows


read_template_csv = read_csv
read_csv_rows = read_csv


def write_csv(
    path: str | Path,
    fieldnames: Iterable[str],
    rows: Iterable[Mapping[str, Any]],
) -> Path:
    """Write a CSV with strict UTF-8 and Python csv newline handling."""
    csv_path = Path(path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    headers = list(fieldnames)
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in headers})
    return csv_path


def _level1_object(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    elif hasattr(value, "dict"):
        value = value.dict()
    if not isinstance(value, Mapping):
        raise ValueError("Level 1 result must be a mapping or Pydantic model")

    payload = dict(value)
    if "level1" in payload:
        nested = payload["level1"]
        if hasattr(nested, "model_dump"):
            nested = nested.model_dump(mode="json")
        elif hasattr(nested, "dict"):
            nested = nested.dict()
        if not isinstance(nested, Mapping):
            raise ValueError("The level1 wrapper contains an invalid value")
        payload = dict(nested)
    return payload


def write_level1_csv(
    template_path: str | Path,
    output_path: str | Path,
    results: Iterable[Any],
) -> Path:
    """Write Level 1 using the supplied template's headers and row order."""
    fieldnames, template_rows = read_csv(template_path)
    result_items = list(results)
    if len(result_items) != len(template_rows):
        raise ValueError(
            f"Level 1 template has {len(template_rows)} rows, "
            f"but {len(result_items)} results were provided"
        )

    output_rows: list[dict[str, Any]] = []
    for template_row, result in zip(template_rows, result_items):
        payload = _level1_object(result)
        if not payload:
            raise ValueError("Level 1 JSON cannot be empty")
        json_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if not json_text or "\r" in json_text or "\n" in json_text:
            raise ValueError("Level 1 JSON must be a non-empty single-line value")

        row = dict(template_row)
        if "json" not in row:
            raise ValueError("Level 1 template must contain a 'json' column")
        row["json"] = json_text
        output_rows.append(row)
    return write_csv(output_path, fieldnames, output_rows)


write_level1 = write_level1_csv


def write_level2_csv(
    template_path: str | Path,
    output_path: str | Path,
    answers_by_bill: Mapping[str, Mapping[str, str]],
) -> Path:
    """Write Level 2 answers while preserving every template field and row."""
    fieldnames, template_rows = read_csv(template_path)
    required = {"bill_id", "question_id", "question", "answer"}
    missing = required.difference(fieldnames)
    if missing:
        raise ValueError(
            "Level 2 template missing required columns: " + ", ".join(sorted(missing))
        )

    output_rows: list[dict[str, Any]] = []
    for template_row in template_rows:
        bill_id = str(template_row.get("bill_id", ""))
        question_id = str(template_row.get("question_id", ""))
        bill_answers = answers_by_bill.get(bill_id, {})
        answer = bill_answers.get(question_id)
        if answer is None or not str(answer).strip():
            raise ValueError(
                f"Missing Level 2 answer for bill {bill_id!r}, question {question_id!r}"
            )
        row = dict(template_row)
        row["answer"] = str(answer).strip()
        output_rows.append(row)
    return write_csv(output_path, fieldnames, output_rows)


write_level2 = write_level2_csv
