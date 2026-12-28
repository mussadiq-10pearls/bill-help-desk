"""Reusable helper functions for the Streamlit UI."""

from __future__ import annotations

import csv
import html
import json
import re
import tempfile
from pathlib import Path
from typing import Any

import streamlit as st

from core.checks import bill_check
from core.extractor import (
    extract_bill,
    get_cache_dir,
    get_cached_result,
    save_cached_result,
    sha256_image,
)
from core.qa import precompute_metrics
from core.schemas import ExtractionWrapper

SOURCE_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = SOURCE_DIR.parent

def _level1(wrapper: ExtractionWrapper) -> dict[str, Any]:
    return wrapper.level1.model_dump(mode="json")

def _load_level1_from_csv(bill_id: str) -> Any:
    level1_path = PROJECT_DIR / "output" / "level1.csv"
    if not level1_path.is_file():
        return None
    try:
        with level1_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("bill_id", "")).strip() != bill_id:
                    continue
                payload = json.loads(row["json"])
                from core.schemas import Level1Extraction

                return Level1Extraction.model_validate(payload)
    except (OSError, csv.Error, json.JSONDecodeError, KeyError, ValueError):
        return None
    return None

def _ocr_metadata(
    image_path: str | Path, wrapper: ExtractionWrapper
) -> ExtractionWrapper:
    """Attach read-only usage/FPA/net-metering metadata without changing extraction logic."""
    try:
        from core.ocr import lines_to_text, ocr_image

        text = lines_to_text(ocr_image(image_path))
    except Exception:
        text = ""

    history = list(wrapper.history)
    usage_history = dict(wrapper.usage_history)
    for entry in history:
        if entry.month and entry.units is not None:
            usage_history[entry.month] = entry.units

    for line in text.splitlines():
        match = re.search(
            r"\b(20\d{2})[-/](\d{1,2})\b.*?([+-]?\d[\d,]*(?:\.\d+)?)",
            line,
            re.IGNORECASE,
        )
        if match and re.search(
            r"\b(units|kwh|consumption|usage|history)\b", line, re.IGNORECASE
        ):
            month = f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"
            try:
                units = float(match.group(3).replace(",", ""))
                if units >= 0:
                    usage_history.setdefault(
                        month,
                        int(units) if units.is_integer() else units,
                    )
            except ValueError:
                pass

        month_match = re.search(
            r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
            r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|"
            r"Dec(?:ember)?)\s*[-/]?(\d{2})(?:20)?\s+([+-]?\d[\d,]*(?:\.\d+)?)",
            line,
            re.IGNORECASE,
        )
        if month_match:
            month_names = {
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
            month_name = month_match.group(1)[:3].lower()
            month_number = month_names.get(month_name)
            if month_number is not None:
                year = int(month_match.group(2))
                month = f"{2000 + year:04d}-{month_number:02d}"
                try:
                    units = float(month_match.group(3).replace(",", ""))
                    if units >= 0:
                        usage_history.setdefault(
                            month,
                            int(units) if units.is_integer() else units,
                        )
                except ValueError:
                    pass

    fpa_details = dict(wrapper.fpa_details)
    if not fpa_details:
        fpa_match = re.search(
            r"(?:total\s*fpa|fpa)\s*[:\-]?\s*([+-]?\d[\d,]*(?:\.\d+)?)",
            text,
            re.IGNORECASE,
        )
        if fpa_match:
            try:
                amount = float(fpa_match.group(1).replace(",", ""))
                fpa_details["amount"] = int(amount) if amount.is_integer() else amount
            except ValueError:
                pass

    net_metered = wrapper.is_net_metered
    evidence = wrapper.net_metering_evidence
    if net_metered is None and text.strip():
        if re.search(
            r"\b(net[\s_-]*meter|net metering|solar|export/import)\b",
            text,
            re.IGNORECASE,
        ):
            net_metered = True
            evidence = "A net-metering or solar indicator is printed on the bill."
        else:
            net_metered = False
            evidence = "No net-metering, solar, export/import, or standard-connection indicator is printed in the available bill text."

    return wrapper.model_copy(
        update={
            "history": history,
            "usage_history": usage_history,
            "fpa_details": fpa_details,
            "is_net_metered": net_metered,
            "net_metering_evidence": evidence,
        }
    )

@st.cache_resource(show_spinner="Loading bill data...")
def ensure_bill_cached(
    bill_id: str,
    image_path: str | Path | bytes | bytearray | memoryview,
) -> ExtractionWrapper:
    """Ensure a selected bill has a complete, reusable cache entry."""
    if isinstance(image_path, (bytes, bytearray, memoryview)):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as temp:
            temp.write(bytes(image_path))
            image_path = Path(temp.name)
    else:
        image_path = Path(image_path)

    image_hash = sha256_image(image_path)
    cached = get_cached_result(image_hash)
    if cached is not None:
        return cached

    wrapper = extract_bill(image_path)
    wrapper = _ocr_metadata(image_path, wrapper)
    save_cached_result(image_hash, wrapper)
    return wrapper

@st.cache_resource(show_spinner="Loading OCR engine...")
def _get_cached_ocr_engine() -> Any:
    from core.ocr import get_ocr_engine

    return get_ocr_engine()

def _load_cached_preview_cases() -> list[tuple[str, ExtractionWrapper]]:
    cases: list[tuple[str, ExtractionWrapper]] = []
    seen: set[str] = set()
    image_names_by_hash: dict[str, str] = {}
    for bills_folder in (
        PROJECT_DIR / "test" / "bills",
        PROJECT_DIR / "bills",
        SOURCE_DIR / "test" / "bills",
        SOURCE_DIR / "bills",
    ):
        if not bills_folder.is_dir():
            continue
        for image_path in bills_folder.iterdir():
            if image_path.is_file() and image_path.suffix.lower() in {
                ".png",
                ".jpg",
                ".jpeg",
                ".tif",
                ".tiff",
                ".bmp",
            }:
                try:
                    image_names_by_hash[sha256_image(image_path)] = image_path.name
                except OSError:
                    continue

    for cache_file in sorted(get_cache_dir().glob("*.json")):
        image_hash = cache_file.stem
        if image_hash in seen:
            continue
        wrapper = get_cached_result(image_hash)
        if wrapper is not None:
            seen.add(image_hash)
            cases.append(
                (
                    image_names_by_hash.get(
                        image_hash, f"Cached case {len(cases) + 1}"
                    ),
                    wrapper,
                )
            )
    return cases

@st.cache_resource(show_spinner="Loading cached bills...")
def _populate_default_cache(folder: str | Path) -> int:
    """Build cache files immediately when the app starts, before bill selection."""
    folder_path = Path(folder)
    if not folder_path.is_dir():
        return 0

    populated = 0
    for image_path in sorted(folder_path.iterdir()):
        if not image_path.is_file() or image_path.suffix.lower() not in {
            ".png",
            ".jpg",
            ".jpeg",
            ".tif",
            ".tiff",
            ".bmp",
        }:
            continue
        try:
            ensure_bill_cached(image_path.stem, image_path)
            populated += 1
        except Exception as exc:
            st.warning(f"Could not cache **{image_path.name}**: {exc}")
    return populated

def _case_signature(cases: list[tuple[str, ExtractionWrapper]]) -> tuple[str, ...]:
    return tuple(name for name, _ in cases)

def _find_original_image(
    selected_name: str | None,
    uploaded_files: list[Any],
    bills_folder: str,
) -> Any:
    from ui.jobs import _validate_image

    if selected_name is None:
        return None

    preview_file = next(
        (file for file in uploaded_files if file.name == selected_name),
        None,
    )
    if preview_file is not None and _validate_image(preview_file):
        return preview_file.getvalue()

    candidate_folders = [
        Path(bills_folder),
        _find_default_bills_folder(),
    ]
    for folder in candidate_folders:
        if folder is None or not folder.is_dir():
            continue
        candidate = next(
            (
                path
                for path in folder.iterdir()
                if path.is_file()
                and path.stem.lower() == Path(selected_name).stem.lower()
            ),
            None,
        )
        if candidate is not None:
            return str(candidate)
    return None

def _display_number(value: Any, suffix: str = "") -> str:
    if value is None:
        return "Not available"
    if isinstance(value, bool):
        text = str(value)
    elif isinstance(value, (int, float)):
        if isinstance(value, float):
            text = f"{value:,.2f}".rstrip("0").rstrip(".")
        else:
            text = f"{value:,}"
    else:
        text = str(value)
        try:
            numeric = float(text.replace(",", "").strip())
            if text.strip().replace(".", "", 1).replace("-", "", 1).isdigit():
                text = f"{numeric:,.2f}".rstrip("0").rstrip(".")
        except (ValueError, AttributeError):
            pass
    return f"{text}{suffix}"

@st.cache_data(show_spinner=False)
def _cached_bill_check(wrapper_payload: dict[str, Any]) -> dict[str, Any]:
    wrapper = ExtractionWrapper.model_validate(wrapper_payload)
    return bill_check(wrapper)

@st.cache_data(show_spinner=False)
def _cached_precompute_metrics(wrapper_payload: dict[str, Any]) -> dict[str, Any]:
    wrapper = ExtractionWrapper.model_validate(wrapper_payload)
    return precompute_metrics(wrapper)

def _case_status(wrapper: ExtractionWrapper) -> str:
    try:
        result = _cached_bill_check(
            wrapper.model_dump(mode="json"),
        )
        return str(result.get("case_status") or result.get("status") or "Needs review")
    except Exception:
        return "Needs review"

def _find_template(level: str) -> Path | None:
    candidates = [
        PROJECT_DIR / "templates" / f"{level}_template.csv",
        PROJECT_DIR / "templates" / f"{level}.csv",
        SOURCE_DIR / "templates" / f"{level}_template.csv",
        SOURCE_DIR / "templates" / f"{level}.csv",
        PROJECT_DIR / "test" / "csv" / f"{level}.csv",
        PROJECT_DIR / "test" / "csv" / f"{level}_template.csv",
        SOURCE_DIR / "test" / "csv" / f"{level}.csv",
        SOURCE_DIR / "test" / "csv" / f"{level}_template.csv",
    ]
    return next((path for path in candidates if path.is_file()), None)

def _find_default_bills_folder() -> Path | None:
    candidates = [
        PROJECT_DIR / "test" / "bills",
        SOURCE_DIR / "test" / "bills",
        PROJECT_DIR / "bills",
        SOURCE_DIR / "bills",
    ]
    return next((path for path in candidates if path.is_dir()), None)

def _batch_generate(bills_folder: str) -> bool:
    level1_template = _find_template("level1")
    level2_template = _find_template("level2")
    if level1_template is None or level2_template is None:
        st.sidebar.error(
            "CSV templates are missing. Place level1_template.csv and "
            "level2_template.csv under source/templates/ or project/templates/."
        )
        return False

    folder = Path(bills_folder)
    if not folder.is_dir():
        st.sidebar.error(f"Bills folder not found: {folder}")
        return False

    try:
        from run_batch import process_batch

        level1_path, level2_path = process_batch(
            folder,
            level1_template,
            level2_template,
            PROJECT_DIR / "output",
        )
        st.sidebar.success(
            f"Generated [{level1_path.name}] and [{level2_path.name}] "
            f"in {PROJECT_DIR / 'output'}"
        )
        st.sidebar.caption(f"{level1_path}\n\n{level2_path}")
        return True
    except Exception as exc:
        st.sidebar.error(f"CSV generation failed: {exc}")
        return False

def _status_badge(status: str) -> str:
    normalized = str(status).strip().lower()
    if normalized in {"match", "ready"}:
        tone = "green"
    elif normalized in {"can't check", "cant check", "unknown"}:
        tone = "gray"
    else:
        tone = "amber"
    return (
        f'<span class="status-badge status-{tone}">'
        f"{html.escape(str(status))}</span>"
    )
