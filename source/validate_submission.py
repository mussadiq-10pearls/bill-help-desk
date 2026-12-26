"""CLI validator for the Bill Helpdesk Assistant submission CSV files."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from core.csv_io import read_csv


PROJECT_DIR = Path(__file__).resolve().parent.parent
SOURCE_DIR = Path(__file__).resolve().parent

REQUIRED_LEVEL1_KEYS = {
    "provider",
    "tariff",
    "sanctioned_load_kw",
    "bill_month",
    "reading_date",
    "issue_date",
    "due_date",
    "previous_reading",
    "current_reading",
    "units_consumed",
    "charges",
    "total_charges",
    "taxes",
    "total_taxes",
    "current_bill",
    "arrears",
    "payable_within_due_date",
    "payable_after_due_date",
}


def validate_level1_csv(path: str | Path) -> list[str]:
    errors: list[str] = []
    csv_path = Path(path)
    try:
        fieldnames, rows = read_csv(csv_path)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        return [f"{csv_path}: could not read CSV: {exc}"]

    if "bill_id" not in fieldnames or "json" not in fieldnames:
        errors.append("level1.csv: required columns 'bill_id' and 'json' are missing")
    if len(rows) != 10:
        errors.append(f"level1.csv: expected 10 rows, found {len(rows)}")

    for row_number, row in enumerate(rows, start=2):
        for column in fieldnames:
            if not str(row.get(column, "")).strip():
                errors.append(
                    f"level1.csv row {row_number}: {column} is empty"
                )
        if not str(row.get("bill_id", "")).strip():
            errors.append(f"level1.csv row {row_number}: bill_id is empty")
        json_text = str(row.get("json", "")).strip()
        if not json_text:
            errors.append(f"level1.csv row {row_number}: json is empty")
            continue
        if "\r" in json_text or "\n" in json_text:
            errors.append(f"level1.csv row {row_number}: json must be single-line")
        try:
            payload = json.loads(json_text)
        except json.JSONDecodeError as exc:
            errors.append(f"level1.csv row {row_number}: invalid JSON ({exc.msg})")
            continue
        if not isinstance(payload, dict):
            errors.append(f"level1.csv row {row_number}: JSON value must be an object")
            continue
        actual_keys = set(payload)
        missing = sorted(REQUIRED_LEVEL1_KEYS - actual_keys)
        extra = sorted(actual_keys - REQUIRED_LEVEL1_KEYS)
        if missing:
            errors.append(
                f"level1.csv row {row_number}: missing required keys: {', '.join(missing)}"
            )
        if extra:
            errors.append(
                f"level1.csv row {row_number}: unexpected keys: {', '.join(extra)}"
            )
    return errors


def validate_level2_csv(
    path: str | Path,
    template_path: str | Path,
) -> list[str]:
    errors: list[str] = []
    csv_path = Path(path)
    try:
        fieldnames, rows = read_csv(csv_path)
        template_fieldnames, template_rows = read_csv(template_path)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        return [f"level2.csv: could not read CSV: {exc}"]

    if fieldnames != template_fieldnames:
        errors.append("level2.csv: column names do not match the template")
    if len(rows) != 120:
        errors.append(f"level2.csv: expected 120 rows, found {len(rows)}")
    if len(rows) != len(template_rows):
        errors.append(
            f"level2.csv: template has {len(template_rows)} rows, submission has {len(rows)}"
        )

    for index in range(min(len(rows), len(template_rows))):
        template_row = template_rows[index]
        row = rows[index]
        for column in template_fieldnames:
            if row.get(column, "") != template_row.get(column, "") and column != "answer":
                errors.append(
                    f"level2.csv row {index + 2}: {column} differs from template"
                )
        if not str(row.get("answer", "")).strip():
            errors.append(f"level2.csv row {index + 2}: answer is empty")
    return errors


def _find_template(level: str) -> Path | None:
    candidates = [
        PROJECT_DIR / "templates" / f"{level}_template.csv",
        PROJECT_DIR / "templates" / f"{level}.csv",
        SOURCE_DIR / "templates" / f"{level}_template.csv",
        SOURCE_DIR / "templates" / f"{level}.csv",
        PROJECT_DIR / "test" / "csv" / f"{level}_template.csv",
        PROJECT_DIR / "test" / "csv" / f"{level}.csv",
    ]
    return next((path for path in candidates if path.is_file()), None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate generated Bill Helpdesk submission CSV files."
    )
    parser.add_argument("--level1", default=None)
    parser.add_argument("--level2", default=None)
    parser.add_argument("--level1-template", default=None)
    parser.add_argument("--level2-template", default=None)
    args = parser.parse_args(argv)

    level1_path = Path(args.level1) if args.level1 else PROJECT_DIR / "output" / "level1.csv"
    level2_path = Path(args.level2) if args.level2 else PROJECT_DIR / "output" / "level2.csv"
    level1_template = Path(args.level1_template) if args.level1_template else None
    level2_template = Path(args.level2_template) if args.level2_template else _find_template("level2")

    errors = validate_level1_csv(level1_path)
    if level2_template is None:
        errors.append("level2.csv: could not locate the Level 2 template CSV")
    else:
        errors.extend(validate_level2_csv(level2_path, level2_template))

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"Validation failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    print("Validation passed: 10 Level 1 rows and 120 Level 2 rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
