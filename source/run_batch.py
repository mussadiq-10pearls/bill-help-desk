"""CLI entry point for generating Level 1 and Level 2 CSV outputs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Iterable

from core.checks import bill_check
from core.csv_io import read_csv, write_level1_csv, write_level2_csv
from core.extractor import ExtractionError, extract_bill
from core.qa import answer_all_questions


SOURCE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SOURCE_DIR.parent


def _find_template(template_dir: Path | None, level: str) -> Path:
    candidates: list[Path] = []
    if template_dir is not None:
        candidates.extend([
            template_dir / f"{level}_template.csv",
            template_dir / f"{level}.csv",
        ])
    candidates.extend([
        PROJECT_DIR / "templates" / f"{level}_template.csv",
        PROJECT_DIR / "templates" / f"{level}.csv",
        SOURCE_DIR / "templates" / f"{level}_template.csv",
        SOURCE_DIR / "templates" / f"{level}.csv",
        PROJECT_DIR / "test" / "csv" / f"{level}_template.csv",
        PROJECT_DIR / "test" / "csv" / f"{level}.csv",
        SOURCE_DIR / "test" / "csv" / f"{level}_template.csv",
        SOURCE_DIR / "test" / "csv" / f"{level}.csv",
    ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"Could not find {level} template CSV. "
        f"Tried: {', '.join(str(path) for path in candidates)}"
    )


def _bill_images(folder: Path) -> list[Path]:
    return sorted(
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
    )


def _match_image(template_bill_id: str, images: Iterable[Path]) -> Path | None:
    exact = template_bill_id.strip().lower()
    for image in images:
        if image.stem.lower() == exact:
            return image
    for image in images:
        if exact in image.stem.lower() or image.stem.lower() in exact:
            return image
    return None


def process_batch(
    bills_folder: str | Path,
    level1_template: str | Path,
    level2_template: str | Path,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    """Extract template-ordered bills and write both output CSV files."""
    bills_dir = Path(bills_folder)
    if not bills_dir.is_dir():
        raise FileNotFoundError(f"Bills folder not found: {bills_dir}")

    level1_template_path = Path(level1_template)
    level2_template_path = Path(level2_template)
    _, level1_rows = read_csv(level1_template_path)
    _, level2_rows = read_csv(level2_template_path)

    images = _bill_images(bills_dir)
    if not level1_rows:
        raise ValueError("Level 1 template contains no data rows")

    wrappers = []
    answers_by_bill: dict[str, dict[str, str]] = {}
    used_images: set[Path] = set()

    for index, template_row in enumerate(level1_rows):
        bill_id = str(template_row.get("bill_id", "")).strip()
        if not bill_id:
            raise ValueError(f"Level 1 template row {index + 1} has an empty bill_id")
        print(
            f"[{index + 1}/{len(level1_rows)}] Processing {bill_id}...",
            flush=True,
        )

        image = _match_image(bill_id, images)
        if image is None and index < len(images):
            candidate = images[index]
            if candidate not in used_images:
                image = candidate
        if image is None:
            raise FileNotFoundError(
                f"No bill image found for template bill_id {bill_id!r}"
            )
        used_images.add(image)

        try:
            wrapper = extract_bill(image)
        except ExtractionError as exc:
            raise RuntimeError(f"Could not extract bill {bill_id}: {exc}") from exc
        print(f"[{index + 1}/{len(level1_rows)}] Extracted {bill_id}", flush=True)

        wrappers.append(wrapper)
        bill_questions = {
            str(row.get("question_id", "")).strip(): str(row.get("question", "")).strip()
            for row in level2_rows
            if str(row.get("bill_id", "")).strip() == bill_id
            and str(row.get("question_id", "")).strip()
            and str(row.get("question", "")).strip()
        }
        answers_by_bill[bill_id] = answer_all_questions(
            wrapper,
            bill_questions if bill_questions else None,
        )
        bill_check(wrapper)
        print(
            f"[{index + 1}/{len(level1_rows)}] Completed {bill_id}",
            flush=True,
        )

    output_path = Path(output_dir)
    level1_path = write_level1_csv(
        level1_template_path,
        output_path / "level1.csv",
        wrappers,
    )
    level2_path = write_level2_csv(
        level2_template_path,
        output_path / "level2.csv",
        answers_by_bill,
    )
    return level1_path, level2_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate Level 1 and Level 2 CSV submissions from bill images."
    )
    parser.add_argument("bills_folder", nargs="?", help="Folder containing bill images")
    parser.add_argument("--bills", "--bills-folder", dest="bills_folder_option")
    parser.add_argument("--level1-template", "--template-level1")
    parser.add_argument("--level2-template", "--template-level2")
    parser.add_argument("--template-dir", "--templates")
    parser.add_argument("--output-dir", "--output", default=None)
    args = parser.parse_args(argv)

    bills_folder = args.bills_folder_option or args.bills_folder
    if bills_folder is None:
        candidates = [
            PROJECT_DIR / "test" / "bills",
            PROJECT_DIR / "bills",
            SOURCE_DIR / "test" / "bills",
            SOURCE_DIR / "bills",
        ]
        bills_folder = next((str(path) for path in candidates if path.is_dir()), None)
    if bills_folder is None:
        parser.error("A bills folder is required")

    template_dir = Path(args.template_dir) if args.template_dir else None
    try:
        level1_template = (
            args.level1_template
            or str(_find_template(template_dir, "level1"))
        )
        level2_template = (
            args.level2_template
            or str(_find_template(template_dir, "level2"))
        )
    except FileNotFoundError as exc:
        parser.error(str(exc))

    output_dir = Path(args.output_dir) if args.output_dir else PROJECT_DIR / "output"

    try:
        level1_path, level2_path = process_batch(
            bills_folder,
            level1_template,
            level2_template,
            output_dir,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Wrote {level1_path}")
    print(f"Wrote {level2_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
