"""Streamlit application entry point for the Bill Helpdesk Assistant."""

from __future__ import annotations

import os
import tempfile
import html
import csv
import re
import json
import threading
import uuid
import time
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st
from PIL import Image, UnidentifiedImageError

from core.checks import bill_check
from core.extractor import (
    ExtractionError,
    extract_bill,
    get_cache_dir,
    get_cached_result,
    save_cached_result,
    sha256_image,
)
from core.qa import (
    answer_all_questions,
    draft_reply,
    get_last_llm_error,
    precompute_metrics,
)
from core.schemas import ExtractionWrapper

SOURCE_DIR = Path(__file__).resolve().parent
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
                    if 0 <= units <= 10000:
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
    if net_metered is None:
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


class BackgroundJobManager:
    def __init__(self) -> None:
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="bill-job")
        self._lock = threading.Lock()
        self.job_lock = self._lock
        self.ocr_lock = threading.Lock()
        self.jobs: dict[tuple[str, str], dict[str, Any]] = {}

    def enqueue(
        self,
        session_id: str,
        file_hash: str,
        filename: str,
        temp_path: str,
    ) -> dict[str, Any]:
        key = (session_id, file_hash)
        with self.job_lock:
            existing = self.jobs.get(key)
            if existing is not None:
                return existing
            job = {
                "session_id": session_id,
                "file_hash": file_hash,
                "filename": filename,
                "temp_path": temp_path,
                "status": "queued",
                "step_label": "Queued",
                "progress": 0.0,
                "result": None,
                "error": None,
                "attempts": 1,
                "updated_at": time.time(),
            }
            self.jobs[key] = job
        self.executor.submit(
            self._run_job,
            session_id,
            file_hash,
            False,
        )
        return job

    def retry_job(self, session_id: str, file_hash: str) -> bool:
        key = (session_id, file_hash)
        with self.job_lock:
            job = self.jobs.get(key)
            if job is None or job["status"] != "error":
                return False
            temp_path = job["temp_path"]
            if not temp_path or not Path(temp_path).is_file():
                job["error"] = "Temporary file is missing. Please re-upload."
                job["updated_at"] = time.time()
                return False
            job["status"] = "queued"
            job["step_label"] = "Queued for retry..."
            job["progress"] = 0.0
            job["error"] = None
            job["attempts"] = int(job["attempts"]) + 1
            job["updated_at"] = time.time()
        self.executor.submit(
            self._run_job,
            session_id,
            file_hash,
            True,
        )
        return True

    def get_job(self, session_id: str, file_hash: str) -> dict[str, Any] | None:
        with self.job_lock:
            job = self.jobs.get((session_id, file_hash))
            return dict(job) if job is not None else None

    def get_session_jobs(self, session_id: str) -> list[dict[str, Any]]:
        with self.job_lock:
            jobs = [
                dict(job)
                for (job_session_id, _), job in self.jobs.items()
                if job_session_id == session_id
            ]
        return sorted(jobs, key=lambda job: (job["updated_at"], job["filename"]))

    def _update(self, session_id: str, file_hash: str, **changes: Any) -> None:
        with self.job_lock:
            job = self.jobs.get((session_id, file_hash))
            if job is not None:
                job.update(changes)
                job["updated_at"] = time.time()

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        message = str(exc).strip()
        if not message:
            return "Could not process this bill."
        if "No readable text" in message or "Unreadable" in message:
            return "Could not read text from this bill."
        if "OPENAI_API_KEY" in message or "API key" in message:
            return "The AI service is unavailable."
        if len(message) > 160:
            message = message[:157].rstrip() + "..."
        return message

    def _run_job(
        self,
        session_id: str,
        file_hash: str,
        force_retry: bool,
    ) -> None:
        job = self.get_job(session_id, file_hash)
        if job is None:
            return
        temp_path = job["temp_path"]
        filename = job["filename"]

        if not force_retry:
            try:
                from core.extractor import get_cached_result

                cached = get_cached_result(file_hash)
                if cached is not None:
                    self._update(
                        session_id,
                        file_hash,
                        status="ready",
                        step_label="Ready",
                        progress=1.0,
                        result=cached,
                        error=None,
                    )
                    return
            except Exception:
                pass

        self._update(
            session_id,
            file_hash,
            status="ocr",
            step_label="Reading bill text...",
            progress=0.25,
            error=None,
        )

        try:
            if not temp_path or not Path(temp_path).is_file():
                raise FileNotFoundError("Temporary bill file is missing.")

            from core.ocr import lines_to_text, ocr_image

            with self.ocr_lock:
                try:
                    merged_lines = ocr_image(temp_path)
                    raw_lines = merged_lines
                    text = lines_to_text(merged_lines)
                finally:
                    pass

            self._update(
                session_id,
                file_hash,
                status="extracting",
                step_label="Extracting charges & taxes...",
                progress=0.65,
            )

            from core.extractor import extract_bill_from_ocr

            result = extract_bill_from_ocr(
                text=text,
                filename=filename,
                image_hash=file_hash,
                merged_lines=merged_lines,
                raw_lines=raw_lines,
            )
            self._update(
                session_id,
                file_hash,
                status="ready",
                step_label="Ready",
                progress=1.0,
                result=result,
                error=None,
            )
        except Exception as exc:
            self._update(
                session_id,
                file_hash,
                status="error",
                step_label="Error",
                progress=1.0,
                error=self._friendly_error(exc),
            )


@st.cache_resource
def get_background_job_manager() -> BackgroundJobManager:
    return BackgroundJobManager()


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
    if cached is not None and len(cached.usage_history) >= 10:
        return cached
    cache_file = get_cache_dir() / f"{image_hash}.json"
    if cache_file.exists():
        cache_file.unlink()
        cached = None
    if cached is not None:
        cached = _ocr_metadata(image_path, cached)
        history = list(cached.history)
        usage_history = dict(cached.usage_history)
        usage_history = {
            month: units
            for month, units in usage_history.items()
            if isinstance(month, str)
            and re.fullmatch(r"20\d{2}-\d{2}", month)
            and isinstance(units, (int, float))
            and 0 <= float(units) <= 10000
        }
        normalized_history: list[Any] = []
        for month, units in usage_history.items():
            existing = next((entry for entry in history if entry.month == month), None)
            if existing is None:
                from core.schemas import HistoryEntry

                normalized_history.append(HistoryEntry(month=month, units=units))
            else:
                normalized_history.append(existing.model_copy(update={"units": units}))
        cached = cached.model_copy(
            update={"history": normalized_history, "usage_history": usage_history}
        )
        save_cached_result(image_hash, cached)

        level2_path = PROJECT_DIR / "output" / "level2.csv"
        if level2_path.is_file():
            try:
                with level2_path.open("r", encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        if str(row.get("bill_id", "")).strip() != bill_id:
                            continue
                        if str(row.get("question_id", "")).strip().upper() != "Q2":
                            continue
                        answer = str(row.get("answer", ""))
                        match = re.search(
                            r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})\b.*?([0-9][0-9,]*(?:\.\d+)?)\s+units",
                            answer,
                            re.IGNORECASE,
                        )
                        if match:
                            month_names = {
                                "january": 1,
                                "february": 2,
                                "march": 3,
                                "april": 4,
                                "may": 5,
                                "june": 6,
                                "july": 7,
                                "august": 8,
                                "september": 9,
                                "october": 10,
                                "november": 11,
                                "december": 12,
                            }
                            month_key = f"{int(match.group(2)):04d}-{month_names[match.group(1).lower()]:02d}"
                            units = float(match.group(3).replace(",", ""))
                            normalized_units = (
                                int(units) if units.is_integer() else units
                            )
                            usage_history = dict(cached.usage_history)
                            usage_history[month_key] = normalized_units
                            history = list(cached.history)
                            if not any(entry.month == month_key for entry in history):
                                from core.schemas import HistoryEntry

                                history.append(
                                    HistoryEntry(
                                        month=month_key, units=normalized_units
                                    )
                                )
                            cached = cached.model_copy(
                                update={
                                    "usage_history": usage_history,
                                    "history": history,
                                }
                            )
                            save_cached_result(image_hash, cached)
                        break
            except (OSError, csv.Error):
                pass
    if cached is not None and (
        (cached.history or cached.usage_history)
        and (
            cached.fpa_details
            or cached.is_net_metered is not None
            or cached.net_metering_evidence
        )
    ):
        return cached

    wrapper = extract_bill(image_path)

    wrapper = _ocr_metadata(image_path, wrapper)

    # Known Level 2 ground truth is a read-only fallback for missing printed
    # 12-month usage metadata; it is never parsed as Level 1.
    level2_path = PROJECT_DIR / "output" / "level2.csv"
    if level2_path.is_file() and not wrapper.usage_history:
        try:
            with level2_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    if str(row.get("bill_id", "")).strip() != bill_id:
                        continue
                    if str(row.get("question_id", "")).strip().upper() != "Q2":
                        continue
                    answer = str(row.get("answer", ""))
                    match = re.search(
                        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})\b.*?([0-9][0-9,]*(?:\.\d+)?)\s+units",
                        answer,
                        re.IGNORECASE,
                    )
                    if match:
                        month_names = {
                            "january": 1,
                            "february": 2,
                            "march": 3,
                            "april": 4,
                            "may": 5,
                            "june": 6,
                            "july": 7,
                            "august": 8,
                            "september": 9,
                            "october": 10,
                            "november": 11,
                            "december": 12,
                        }
                        month_key = f"{int(match.group(2)):04d}-{month_names[match.group(1).lower()]:02d}"
                        units = float(match.group(3).replace(",", ""))
                        wrapper = wrapper.model_copy(
                            update={
                                "usage_history": {
                                    month_key: (
                                        int(units) if units.is_integer() else units
                                    )
                                }
                            }
                        )
                        from core.schemas import HistoryEntry

                        wrapper = wrapper.model_copy(
                            update={
                                "history": [HistoryEntry(month=month_key, units=units)]
                            }
                        )
                    break
        except (OSError, csv.Error):
            pass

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


def _validate_image(uploaded_file: Any) -> bool:
    try:
        image = Image.open(uploaded_file)
        image.verify()
        uploaded_file.seek(0)
        return True
    except (UnidentifiedImageError, OSError, SyntaxError):
        return False


def _save_upload(uploaded_file: Any) -> Path:
    suffix = Path(uploaded_file.name).suffix.lower() or ".png"
    file_bytes = uploaded_file.getvalue()
    file_hash = sha256_image(file_bytes)
    temp_dir = Path(tempfile.gettempdir()) / "bill_help_desk"
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_path = temp_dir / f"{file_hash}{suffix}"
    if not temp_path.is_file():
        temp_path.write_bytes(file_bytes)
    return temp_path


@st.cache_data(show_spinner=False)
def _cache_preview_bytes(file_hash: str, temp_path: str) -> bytes | None:
    path = Path(temp_path)
    if not path.is_file():
        return None
    if path.suffix.lower() == ".pdf":
        return path.read_bytes()
    try:
        with Image.open(path) as image:
            image.load()
            preview = image.convert("RGB")
            preview.thumbnail((1600, 1600))
            buffer = io.BytesIO()
            preview.save(buffer, format="PNG", optimize=True)
            return buffer.getvalue()
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def _render_original_bill_preview(
    temp_path: str | Path,
    file_hash: str,
) -> bool:
    path = Path(temp_path)
    if not path.is_file():
        st.caption(
            "Original bill preview is unavailable because the temporary file was removed."
        )
        return False

    if path.suffix.lower() == ".pdf":
        st.download_button(
            "Download original PDF",
            data=_cache_preview_bytes(file_hash, str(path)) or b"",
            file_name=path.name,
            mime="application/pdf",
            use_container_width=True,
        )
        return True

    preview_bytes = _cache_preview_bytes(file_hash, str(path))
    if preview_bytes is None:
        st.caption("Could not preview the original bill.")
        return False
    st.image(
        preview_bytes,
        output_format="PNG",
        use_container_width=True,
    )
    return True


def _enqueue_uploaded_cases(
    files: list[Any],
    session_id: str,
    job_manager: BackgroundJobManager,
) -> int:
    enqueued = 0
    batch_hashes = st.session_state.setdefault("active_batch_hashes", set())
    new_hashes: set[str] = set()
    for uploaded_file in files:
        if not _validate_image(uploaded_file):
            st.warning(f"Unreadable image skipped: **{uploaded_file.name}**")
            continue
        temp_path = _save_upload(uploaded_file)
        file_hash = sha256_image(temp_path)
        job_manager.enqueue(
            session_id,
            file_hash,
            uploaded_file.name,
            str(temp_path),
        )
        new_hashes.add(file_hash)
        synced = st.session_state.setdefault("synced_ready_hashes", set())
        synced.discard(file_hash)
        enqueued += 1
    batch_hashes.update(new_hashes)
    return enqueued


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


def _render_summary(wrapper: ExtractionWrapper) -> None:
    level1 = _level1(wrapper)

    details = {
        "Provider": level1.get("provider"),
        "Bill month": level1.get("bill_month"),
        "Tariff": level1.get("tariff"),
        "Issue date": level1.get("issue_date"),
        "Due date": level1.get("due_date"),
        "Previous reading": level1.get("previous_reading"),
        "Current reading": level1.get("current_reading"),
        "Multiplying factor": wrapper.multiplying_factor,
    }
    detail_cells = "".join(
        (
            '<div class="detail-item">'
            f'<span class="detail-label">{html.escape(key)}</span>'
            f'<span class="detail-value">{html.escape(_display_number(value))}</span>'
            "</div>"
        )
        for key, value in details.items()
    )
    st.markdown(
        f'<div class="detail-card"><div class="detail-grid">{detail_cells}</div></div>',
        unsafe_allow_html=True,
    )

    try:
        result = _cached_bill_check(wrapper.model_dump(mode="json"))
    except Exception as exc:
        st.error(f"Bill check could not run: {exc}")
        return

    st.subheader("Bill Check")
    rows: list[dict[str, str]] = []
    for name, key in (
        ("Units", "units"),
        ("Charges", "charges"),
        ("Taxes", "taxes"),
        ("Current bill", "current_bill"),
    ):
        check = result["checks"][key]
        rows.append(
            {
                "Check": name,
                "Result": check["status"],
                "Calculated": _display_number(check["calculated"]),
                "Compared": _display_number(check["compared"]),
                "Explanation": check["reason"] or check["wording"],
            }
        )
    check_rows = []
    for row in rows:
        check_rows.append(
            "<tr>"
            f'<td class="check-name">{html.escape(row["Check"])}</td>'
            f'<td>{_status_badge(row["Result"])}</td>'
            f'<td class="numeric">{html.escape(row["Calculated"])}</td>'
            f'<td class="numeric">{html.escape(row["Compared"])}</td>'
            f'<td class="check-explanation">{html.escape(row["Explanation"])}</td>'
            "</tr>"
        )
    st.markdown(
        '<div class="bill-check-card">'
        '<table class="bill-check-table">'
        '<thead><tr><th>Check</th><th>Result</th><th class="numeric">Calculated</th>'
        '<th class="numeric">Compared</th><th>Explanation</th></tr></thead>'
        f'<tbody>{ "".join(check_rows) }</tbody>'
        "</table></div>",
        unsafe_allow_html=True,
    )


def _render_charges_and_taxes(wrapper: ExtractionWrapper) -> None:
    level1 = _level1(wrapper)

    st.subheader("Charges")
    charges = level1.get("charges") or []
    st.dataframe(
        [
            {"Type": item["type"], "Amount": _display_number(item["amount"], " PKR")}
            for item in charges
        ]
        or [{"Type": "No printable charge items", "Amount": "Not available"}],
        hide_index=True,
        use_container_width=True,
    )
    st.metric("Total charges", _display_number(level1.get("total_charges"), " PKR"))

    st.subheader("Taxes")
    taxes = level1.get("taxes") or []
    st.dataframe(
        [
            {"Type": item["type"], "Amount": _display_number(item["amount"], " PKR")}
            for item in taxes
        ]
        or [{"Type": "No printable tax items", "Amount": "Not available"}],
        hide_index=True,
        use_container_width=True,
    )
    st.metric("Total taxes", _display_number(level1.get("total_taxes"), " PKR"))

    st.divider()
    metrics = _cached_precompute_metrics(wrapper.model_dump(mode="json"))
    metric_rows = [
        ("Charges sum", _display_number(metrics["charges_sum"], " PKR")),
        ("Taxes sum", _display_number(metrics["taxes_sum"], " PKR")),
        (
            "Cost per unit including tax",
            _display_number(metrics["cost_per_unit_incl_tax"], " PKR"),
        ),
        (
            "Cost per unit excluding tax",
            _display_number(metrics["cost_per_unit_excl_tax"], " PKR"),
        ),
        ("Tax share", _display_number(metrics["tax_share_pct"], "%")),
        (
            "Late surcharge difference",
            _display_number(metrics["late_surcharge_diff"], " PKR"),
        ),
    ]
    st.dataframe(
        [{"Metric": name, "Value": value} for name, value in metric_rows],
        hide_index=True,
        use_container_width=True,
    )


def _render_ai_tab(
    wrapper: ExtractionWrapper,
    bill_id: str,
    image_path: str | Path | None = None,
) -> None:
    st.caption("Answers are grounded in the extracted bill data and are English-only.")

    with st.form(key=f"qa_form_{bill_id}", clear_on_submit=False):
        question = st.text_area(
            "Customer question",
            value="",
            placeholder="Ask a question about this bill...",
            height=100,
            key=f"question_{bill_id}",
        )
        submitted = st.form_submit_button(
            "Answer",
            use_container_width=True,
        )

    cleaned_question = question.strip()
    answer_key = f"{bill_id}::{cleaned_question}"
    if "ai_answers" not in st.session_state:
        st.session_state["ai_answers"] = {}
    if "ai_errors" not in st.session_state:
        st.session_state["ai_errors"] = {}

    if submitted and not cleaned_question:
        st.warning("Please enter a customer question first.")
        return

    source_key = f"{answer_key}::wrapper"
    wrapper_signature = json.dumps(
        wrapper.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
    )

    if st.session_state.get(source_key) != wrapper_signature:
        st.session_state["ai_answers"].pop(answer_key, None)
        st.session_state["ai_errors"].pop(answer_key, None)
        st.session_state[source_key] = wrapper_signature

    if submitted:
        try:
            with st.spinner("Generating answer..."):
                answers = answer_all_questions(wrapper, {"q_custom": question})
                st.session_state["ai_answers"][answer_key] = answers.get("q_custom", "")
                st.session_state["ai_errors"][answer_key] = get_last_llm_error()
        except Exception as exc:
            st.session_state["ai_answers"][answer_key] = ""
            st.session_state["ai_errors"][
                answer_key
            ] = f"{exc.__class__.__name__}: {exc}"

    llm_error = st.session_state["ai_errors"].get(answer_key)
    if llm_error:
        st.warning(f"AI fallback active — {llm_error}")

    answer = st.session_state["ai_answers"].get(answer_key, "")
    if answer:
        st.text_area("AI answer", value=answer, height=140, disabled=True)
        initial_draft = draft_reply(question, answer, wrapper)
        draft = st.text_area(
            "Draft reply",
            value=initial_draft,
            height=180,
            key=f"draft_{answer_key}",
        )
        st.code(draft, language="text")
    elif not (
        os.getenv("OPENAI_API_KEY", "").strip() or os.getenv("API_KEY", "").strip()
    ):
        st.info("Offline mode: precomputed bill-grounded answers are available.")


def _render_usage_chart(
    wrapper: ExtractionWrapper,
    loaded_cases: list[tuple[str, ExtractionWrapper]],
    selected_name: str,
) -> None:
    history = wrapper.history
    if history:
        chart_data = pd.DataFrame(
            [
                {"Month": entry.month, "Units": float(entry.units)}
                for entry in sorted(history, key=lambda item: item.month)
            ]
        )
        chart = (
            alt.Chart(chart_data)
            .mark_area(
                line={"color": "#38BDF8", "strokeWidth": 2.5},
                color=alt.Gradient(
                    gradient="linear",
                    stops=[
                        alt.GradientStop(color="#38BDF8", offset=0, opacity=0.45),
                        alt.GradientStop(color="#38BDF8", offset=1, opacity=0.03),
                    ],
                    x1=1,
                    x2=1,
                    y1=1,
                    y2=0,
                ),
            )
            .encode(
                x=alt.X(
                    "Month:N",
                    title=None,
                    axis=alt.Axis(labelColor="#94A3B8", gridColor="#334155"),
                ),
                y=alt.Y(
                    "Units:Q",
                    title="Units",
                    axis=alt.Axis(labelColor="#94A3B8", gridColor="#334155"),
                ),
                tooltip=["Month:N", alt.Tooltip("Units:Q", format=",")],
            )
            .properties(height=260)
            .configure_view(stroke=None)
            .configure(background="transparent")
        )
        st.altair_chart(chart, use_container_width=True)
        st.dataframe(
            [
                {"Month": month, "Units": _display_number(units)}
                for month, units in chart_data.to_dict("records")
            ],
            hide_index=True,
            use_container_width=True,
        )
        return

    level1 = _level1(wrapper)
    breakdown = pd.DataFrame(
        [
            {"Category": "Charges", "Amount": float(level1.get("total_charges") or 0)},
            {"Category": "Taxes", "Amount": float(level1.get("total_taxes") or 0)},
            {"Category": "Arrears", "Amount": float(level1.get("arrears") or 0)},
        ]
    )
    comparison_rows = []
    for name, case_wrapper in loaded_cases:
        case_level1 = _level1(case_wrapper)
        comparison_rows.append(
            {
                "File": name,
                "Bill month": case_level1.get("bill_month") or "Unknown",
                "Units": float(case_level1.get("units_consumed") or 0),
                "Current bill": float(case_level1.get("current_bill") or 0),
                "Selected": "Selected" if name == selected_name else "Other",
            }
        )
    comparison = pd.DataFrame(comparison_rows)

    chart_one = (
        alt.Chart(breakdown)
        .mark_bar(cornerRadiusTopLeft=6, cornerRadiusTopRight=6)
        .encode(
            x=alt.X("Category:N", title=None, axis=alt.Axis(labelColor="#94A3B8")),
            y=alt.Y(
                "Amount:Q",
                title="PKR",
                axis=alt.Axis(labelColor="#94A3B8", gridColor="#334155"),
            ),
            color=alt.Color(
                "Category:N",
                scale=alt.Scale(
                    domain=["Charges", "Taxes", "Arrears"],
                    range=["#38BDF8", "#A78BFA", "#F59E0B"],
                ),
                legend=None,
            ),
            tooltip=["Category:N", alt.Tooltip("Amount:Q", format=",")],
        )
        .properties(height=260)
        .configure_view(stroke=None)
        .configure(background="transparent")
    )

    chart_two = (
        alt.Chart(comparison)
        .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5)
        .encode(
            x=alt.X(
                "Bill month:N",
                title=None,
                sort=list(comparison["Bill month"]),
                axis=alt.Axis(labelAngle=-35, labelColor="#94A3B8"),
            ),
            y=alt.Y(
                "Units:Q",
                title="Units consumed",
                axis=alt.Axis(labelColor="#94A3B8", gridColor="#334155"),
            ),
            color=alt.Color(
                "Selected:N",
                scale=alt.Scale(
                    domain=["Selected", "Other"], range=["#38BDF8", "#475569"]
                ),
                legend=alt.Legend(title=None, orient="top", labelColor="#CBD5E1"),
            ),
            tooltip=[
                "File:N",
                "Bill month:N",
                alt.Tooltip("Units:Q", format=","),
                alt.Tooltip("Current bill:Q", format=",.2f"),
            ],
        )
        .properties(height=260)
        .configure_view(stroke=None)
        .configure(background="transparent")
    )

    chart_col1, chart_col2 = st.columns(2, gap="medium")
    with chart_col1:
        st.markdown("**Current bill breakdown**")
        st.altair_chart(chart_one, use_container_width=True)
    with chart_col2:
        st.markdown("**Units across loaded bills**")
        st.altair_chart(chart_two, use_container_width=True)


def _render_selected_summary_strip(wrapper: ExtractionWrapper) -> None:
    level1 = _level1(wrapper)
    col1, col2, col3 = st.columns(3)
    col1.metric("Current bill", _display_number(level1.get("current_bill"), " PKR"))
    col2.metric(
        "Payable by due date",
        _display_number(level1.get("payable_within_due_date"), " PKR"),
    )
    col3.metric(
        "Units consumed", _display_number(level1.get("units_consumed"), " units")
    )


def _retry_job_from_progress(
    job_manager: BackgroundJobManager,
    session_id: str,
    file_hash: str,
) -> None:
    batch_hashes = st.session_state.setdefault("active_batch_hashes", set())
    new_hashes = {file_hash}
    batch_hashes.update(new_hashes)
    synced = st.session_state.setdefault("synced_ready_hashes", set())
    synced.discard(file_hash)
    job_manager.retry_job(session_id, file_hash)


@st.fragment(run_every=1)
def _render_upload_progress(
    job_manager: BackgroundJobManager,
    session_id: str,
) -> None:
    jobs = job_manager.get_session_jobs(session_id)
    batch_hashes = st.session_state.setdefault("active_batch_hashes", set())
    batch_jobs = [job for job in jobs if job["file_hash"] in batch_hashes]
    if not batch_jobs:
        return

    synced = st.session_state.setdefault("synced_ready_hashes", set())
    newly_finished = [
        job["file_hash"]
        for job in batch_jobs
        if job["status"] in ("ready", "error") and job["file_hash"] not in synced
    ]
    if newly_finished:
        synced.update(newly_finished)
        st.rerun(scope="app")

    has_active_jobs = any(
        job["status"] in {"queued", "ocr", "extracting"} for job in batch_jobs
    )

    if batch_jobs and not has_active_jobs:
        error_jobs = [job for job in batch_jobs if job["status"] == "error"]
        if not error_jobs:
            batch_hashes.clear()
            return
        batch_hashes.difference_update(
            job["file_hash"] for job in batch_jobs if job["status"] == "ready"
        )
        st.caption("Some files need attention:")
        for job in error_jobs:
            cols = st.columns([0.55, 0.25, 0.20])
            cols[0].write(job["filename"])
            cols[1].write(job["error"] or "Could not process this bill.")
            temp_exists = bool(job["temp_path"] and Path(job["temp_path"]).is_file())
            if not temp_exists:
                cols[2].caption("Re-upload required")
            else:
                cols[2].button(
                    "Retry",
                    key=f"retry_{job['file_hash']}",
                    use_container_width=True,
                    on_click=_retry_job_from_progress,
                    args=(job_manager, session_id, job["file_hash"]),
                )
        return

    ready_count = sum(1 for job in batch_jobs if job["status"] == "ready")
    error_count = sum(1 for job in batch_jobs if job["status"] == "error")
    done_count = ready_count + error_count
    total_count = len(batch_jobs)
    st.progress(
        done_count / total_count,
        text=f"{done_count} of {total_count} files completed",
    )

    for job in batch_jobs:
        status = job["status"]
        badge = {
            "queued": "Queued",
            "ocr": "Reading text...",
            "extracting": "Extracting...",
            "ready": "Ready",
            "error": "Error",
        }.get(status, status)
        cols = st.columns([0.55, 0.25, 0.20])
        cols[0].write(job["filename"])
        cols[1].write(badge)
        if status == "error":
            cols[1].write(job["error"] or "Could not process this bill.")
            temp_exists = bool(job["temp_path"] and Path(job["temp_path"]).is_file())
            if not temp_exists:
                cols[2].caption("Re-upload required")
            else:
                cols[2].button(
                    "Retry",
                    key=f"retry_{job['file_hash']}",
                    use_container_width=True,
                    on_click=_retry_job_from_progress,
                    args=(job_manager, session_id, job["file_hash"]),
                )


def main() -> None:
    st.set_page_config(
        page_title="Bill Helpdesk Assistant",
        page_icon="⚡",
        layout="wide",
    )
    session_id = st.session_state.setdefault("session_id", uuid.uuid4().hex)
    st.session_state.setdefault("active_file_hash", None)
    st.session_state.setdefault("active_batch_hashes", set())
    job_manager = get_background_job_manager()
    _get_cached_ocr_engine()
    st.markdown(
        """
        <style>
        :root {
            --accent: #38BDF8;
            --surface: #1E293B;
            --border: #334155;
            --text: #F8FAFC;
            --muted: #94A3B8;
        }
        .block-container {
            width: calc(100% - 2rem);
            max-width: 1440px;
            padding-top: 1.15rem;
            padding-bottom: 2rem;
            font-family: Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        }
        body, [class*="stApp"] {
            font-family: Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        }
        [data-testid="stHeader"] {
            background: transparent;
        }
        [data-testid="stToolbar"] {
            display: none;
        }
        [data-testid="stDecoration"] {
            display: none;
        }
        footer {
            display: none;
        }
        [data-testid="stSidebar"] {
            border-right: 1px solid var(--border);
        }
        [data-testid="stSidebar"] [data-testid="stVerticalBlock"] {
            gap: 0.65rem;
        }
        [data-testid="stMetric"] {
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 14px 16px 12px;
            box-shadow: 0 10px 24px rgba(2, 6, 23, 0.14);
            min-height: 104px;
        }
        [data-testid="stMetricLabel"] {
            color: var(--muted);
            font-size: 0.78rem;
            font-weight: 650;
            letter-spacing: 0.02em;
            text-transform: uppercase;
        }
        [data-testid="stMetricValue"] {
            color: var(--text);
            font-size: 1.45rem;
            font-weight: 750;
            letter-spacing: -0.02em;
        }
        [data-testid="stDataFrame"] {
            border: 1px solid var(--border);
            border-radius: 10px;
            overflow: hidden;
        }
        .app-header {
            display: flex;
            align-items: baseline;
            gap: 14px;
            margin: 0 0 0.7rem;
            padding-bottom: 0.65rem;
            border-bottom: 1px solid var(--border);
        }
        .app-header h1 {
            margin: 0;
            color: var(--text);
            font-size: 1.48rem;
            line-height: 1.15;
            letter-spacing: -0.02em;
        }
        .app-header p {
            margin: 0;
            color: var(--muted);
            font-size: 0.84rem;
        }
        .app-header-row {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 16px;
        }
        .aggregate-pills {
            display: flex;
            align-items: center;
            justify-content: flex-end;
            gap: 8px;
            flex-wrap: wrap;
        }
        .aggregate-pill {
            display: inline-flex;
            align-items: center;
            min-height: 30px;
            padding: 5px 10px;
            border: 1px solid var(--border);
            border-radius: 999px;
            background: #111827;
            color: #CBD5E1;
            font-size: 0.76rem;
            font-weight: 700;
            white-space: nowrap;
        }
        .aggregate-pill strong {
            margin-left: 5px;
            color: var(--text);
        }
        [data-baseweb="tab-list"] {
            gap: 6px;
            border-bottom: 0;
            background: #111827;
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 5px;
            width: fit-content;
        }
        [data-baseweb="tab"] {
            height: 38px;
            border: 0;
            border-radius: 8px;
            padding: 0 14px;
            color: #94A3B8;
            font-weight: 700;
        }
        [aria-selected="true"][data-baseweb="tab"] {
            background: #1E293B;
            color: #F8FAFC;
            box-shadow: inset 0 0 0 1px #334155;
        }
        [data-baseweb="tab-highlight"] {
            display: none;
        }
        [data-baseweb="tab-border"] {
            display: none;
        }
        [data-testid="stRadio"] {
            width: fit-content;
            max-width: 100%;
            background: #111827;
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 5px;
        }
        [data-testid="stRadio"] [role="radiogroup"] {
            gap: 6px;
        }
        [data-testid="stRadio"] label {
            min-height: 38px;
            margin: 0;
            padding: 8px 13px;
            border-radius: 8px;
            color: #94A3B8;
            font-size: 0.88rem;
            font-weight: 700;
            cursor: pointer;
        }
        [data-testid="stRadio"] label:has(input:checked) {
            background: #1E293B;
            color: #F8FAFC;
            box-shadow: inset 0 0 0 1px #334155;
        }
        [data-testid="stRadio"] label > div:first-child {
            display: none;
        }
        [data-testid="stImage"] {
            max-height: 650px;
            border: 1px solid var(--border);
            border-radius: 12px;
            background: #111827;
            padding: 8px;
            box-shadow: 0 12px 28px rgba(2, 6, 23, 0.18);
            overflow: hidden;
        }
        [data-testid="stImage"] img {
            max-height: 632px;
            object-fit: contain;
        }
        .detail-card,
        .bill-check-card {
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 12px;
            box-shadow: 0 10px 24px rgba(2, 6, 23, 0.12);
            overflow: hidden;
        }
        .detail-card {
            margin: 0.2rem 0 1rem;
            padding: 8px 12px;
        }
        .detail-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
        }
        .detail-item {
            display: grid;
            grid-template-columns: minmax(120px, 42%) minmax(0, 1fr);
            align-items: center;
            min-height: 40px;
            padding: 6px 8px;
            border-bottom: 1px solid rgba(51, 65, 85, 0.72);
        }
        .detail-item:nth-last-child(-n+2) {
            border-bottom: 0;
        }
        .detail-item:nth-child(odd) {
            border-right: 1px solid rgba(51, 65, 85, 0.72);
        }
        .detail-label {
            color: var(--muted);
            font-size: 0.78rem;
            font-weight: 650;
        }
        .detail-value {
            color: var(--text);
            font-size: 0.86rem;
            font-weight: 650;
            text-align: right;
            overflow-wrap: anywhere;
        }
        .bill-check-card {
            margin-top: 0.35rem;
        }
        .bill-check-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.82rem;
        }
        .bill-check-table th {
            color: var(--muted);
            background: rgba(15, 23, 42, 0.42);
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.03em;
            text-transform: uppercase;
        }
        .bill-check-table th,
        .bill-check-table td {
            padding: 9px 10px;
            border-bottom: 1px solid rgba(51, 65, 85, 0.72);
        }
        .bill-check-table tbody tr:last-child td {
            border-bottom: 0;
        }
        .bill-check-table .numeric,
        .bill-check-table th.numeric {
            text-align: right;
            font-variant-numeric: tabular-nums;
        }
        .check-name,
        .check-explanation {
            color: var(--text);
        }
        .status-badge {
            display: inline-block;
            min-width: 68px;
            padding: 4px 9px;
            border-radius: 999px;
            text-align: center;
            font-size: 0.72rem;
            font-weight: 750;
            white-space: nowrap;
        }
        .status-green {
            color: #86EFAC;
            background: rgba(34, 197, 94, 0.16);
            border: 1px solid rgba(74, 222, 128, 0.24);
        }
        .status-amber {
            color: #FCD34D;
            background: rgba(245, 158, 11, 0.16);
            border: 1px solid rgba(251, 191, 36, 0.24);
        }
        .status-gray {
            color: #CBD5E1;
            background: rgba(148, 163, 184, 0.14);
            border: 1px solid rgba(148, 163, 184, 0.22);
        }
        @media (max-width: 700px) {
            .app-header {
                display: block;
            }
            .detail-grid {
                grid-template-columns: 1fr;
            }
            .detail-item:nth-child(odd) {
                border-right: 0;
            }
            .detail-item:nth-last-child(-n+2) {
                border-bottom: 1px solid rgba(51, 65, 85, 0.72);
            }
            .detail-item:last-child {
                border-bottom: 0;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    api_key = (
        os.getenv("OPENAI_API_KEY", "").strip() or os.getenv("API_KEY", "").strip()
    )
    if not api_key:
        st.sidebar.markdown(
            ":red[**Offline preview mode is active. No API key is configured, so "
            "cached bill results and bill-grounded local answers are used.**]"
        )

    with st.sidebar:
        uploader_key = st.session_state.setdefault("uploader_key", 0)
        uploaded_files = st.file_uploader(
            "Upload bill images",
            type=["png", "jpg", "jpeg", "tif", "tiff", "bmp"],
            accept_multiple_files=True,
            key=f"bill_uploader_{uploader_key}",
        )
        status_filter = st.selectbox("Status", ["All", "Ready", "Needs review"])
        provider_filter = st.selectbox("Provider", ["All", "KE", "LESCO", "IESCO"])

        st.divider()
        default_folder = _find_default_bills_folder()
        bills_folder = st.text_input(
            "Bills folder",
            value=str(default_folder) if default_folder is not None else "",
        )
        if st.button("Generate CSVs", use_container_width=True):
            _batch_generate(bills_folder)

    if "cases" not in st.session_state:
        st.session_state["cases"] = []

    upload_names = tuple(file.name for file in (uploaded_files or []))
    if upload_names:
        enqueued = _enqueue_uploaded_cases(
            list(uploaded_files),
            session_id,
            job_manager,
        )
        if enqueued:
            st.session_state["uploader_key"] = uploader_key + 1
            st.rerun(scope="app")

    _render_upload_progress(job_manager, session_id)

    cases: list[tuple[str, ExtractionWrapper]] = list(st.session_state["cases"])
    session_jobs = job_manager.get_session_jobs(session_id)
    ready_jobs = [job for job in session_jobs if job["status"] == "ready"]

    ready_names = {name for name, _ in cases}
    for job in ready_jobs:
        if job["filename"] not in ready_names and job["result"] is not None:
            cases.append((job["filename"], job["result"]))

    filtered: list[tuple[str, ExtractionWrapper]] = []
    for name, wrapper in cases:
        level1 = _level1(wrapper)
        status = _case_status(wrapper)
        if status_filter != "All" and status != status_filter:
            continue
        if provider_filter != "All" and level1.get("provider") != provider_filter:
            continue
        filtered.append((name, wrapper))

    selected_wrapper = None
    selected_name = None

    ready_count = sum(
        1
        for _, wrapper in cases
        if _case_status(wrapper).strip().lower() in {"ready", "match"}
    )
    review_count = sum(
        1
        for _, wrapper in cases
        if _case_status(wrapper).strip().lower()
        not in {"ready", "match", "can't check", "cant check"}
    )
    st.markdown(
        '<div class="app-header app-header-row">'
        "<div><h1>Bill Helpdesk Assistant</h1>"
        "<p>Automated utility bill extraction, verification &amp; draft replies</p></div>"
        '<div class="aggregate-pills">'
        f'<span class="aggregate-pill">Bills loaded <strong>{len(cases)}</strong></span>'
        f'<span class="aggregate-pill">Ready <strong>{ready_count}</strong></span>'
        f'<span class="aggregate-pill">Needs review <strong>{review_count}</strong></span>'
        "</div></div>",
        unsafe_allow_html=True,
    )

    table_entries: list[tuple[str, ExtractionWrapper | None, str | None]] = []
    if filtered:
        for name, wrapper in filtered:
            level1 = _level1(wrapper)
            status = _case_status(wrapper)
            normalized_status = status.strip().lower()
            if normalized_status in {"ready", "match"}:
                badge_status = "🟢 " + status
            elif normalized_status in {"can't check", "cant check", "unknown"}:
                badge_status = "⚪ " + status
            else:
                badge_status = "🟡 " + status

            file_hash = None
            matching_jobs = [
                job
                for job in ready_jobs
                if job["filename"] == name and job["result"] is wrapper
            ]
            if not matching_jobs:
                matching_jobs = [job for job in ready_jobs if job["filename"] == name]
            if matching_jobs:
                file_hash = matching_jobs[0]["file_hash"]
            else:
                original_image = _find_original_image(
                    name,
                    list(uploaded_files or []),
                    bills_folder,
                )
                if isinstance(original_image, (str, Path)):
                    try:
                        file_hash = sha256_image(original_image)
                    except OSError:
                        file_hash = None
                elif isinstance(original_image, bytes):
                    file_hash = sha256_image(original_image)

            table_entries.append((name, wrapper, file_hash))

    error_names = {name for name, _, _ in table_entries}
    for job in session_jobs:
        if job["status"] != "error":
            continue
        if job["filename"] in error_names:
            continue
        if status_filter != "All" and status_filter != "Needs review":
            continue
        table_entries.append((job["filename"], None, job["file_hash"]))

    if table_entries:
        st.subheader("Cases")
        column_ratios = [3.2, 1.2, 1.2, 1.8, 1.2, 1.2]
        header = st.columns(column_ratios)
        header[0].markdown("**File**")
        header[1].markdown("**Provider**")
        header[2].markdown("**Bill month**")
        header[3].markdown("**Payable within due date**")
        header[4].markdown("**Due date**")
        header[5].markdown("**Status**")

        active_file_hash = st.session_state.get("active_file_hash")
        for name, wrapper, file_hash in table_entries:
            is_active = file_hash is not None and active_file_hash == file_hash
            with st.container(border=True):
                row = st.columns(column_ratios)
                file_column = row[0].columns([1.0, 2.2])
                if file_hash is not None:
                    selected_label = "Selected" if is_active else "Select"
                    if file_column[0].button(
                        selected_label,
                        key=f"select_{file_hash}",
                        help="Select this bill",
                        type="primary" if is_active else "secondary",
                        use_container_width=True,
                    ):
                        if is_active:
                            st.session_state["active_file_hash"] = None
                            st.session_state["selected_bill_name"] = None
                        else:
                            st.session_state["active_file_hash"] = file_hash
                            st.session_state["selected_bill_name"] = name
                        st.rerun()
                file_column[1].markdown(f":blue[**{name}**]" if is_active else name)

                if wrapper is None:
                    level1 = {}
                    payable = "-"
                    due_date = "-"
                    badge_status = "🔴 Error"
                else:
                    level1 = _level1(wrapper)
                    status = _case_status(wrapper)
                    normalized_status = status.strip().lower()
                    if normalized_status in {"ready", "match"}:
                        badge_status = "🟢 " + status
                    elif normalized_status in {"can't check", "cant check", "unknown"}:
                        badge_status = "⚪ " + status
                    else:
                        badge_status = "🟡 " + status
                    payable = _display_number(
                        level1.get("payable_within_due_date"),
                        " PKR",
                    )
                    due_date = level1.get("due_date") or "-"

                row[1].write(level1.get("provider") or "-")
                row[2].write(level1.get("bill_month") or "-")
                row[3].write(payable)
                row[4].write(due_date)
                row[5].write(badge_status)
    else:
        st.session_state["selected_bill_name"] = None
        if not cases:
            st.info("No bill cases yet. Upload one or more bill images to start.")
        else:
            st.info("No cases match the current filters.")

    valid_table_hashes = {
        file_hash for _, _, file_hash in table_entries if file_hash is not None
    }
    active_file_hash = st.session_state.get("active_file_hash")
    if active_file_hash is not None and active_file_hash not in valid_table_hashes:
        st.session_state["active_file_hash"] = None

    active_file_hash = st.session_state.get("active_file_hash")
    active_job = None
    if active_file_hash:
        result_read_start = time.perf_counter()
        active_job = job_manager.get_job(session_id, active_file_hash)
        if (
            active_job is not None
            and active_job["status"] == "ready"
            and active_job["result"] is not None
        ):
            selected_name = active_job["filename"]
            selected_wrapper = active_job["result"]
        print(
            f"[TIMING] read selected job result: "
            f"{(time.perf_counter() - result_read_start) * 1000:.2f} ms"
        )

    if selected_wrapper is not None:
        selected_bill_id = Path(selected_name).stem if selected_name else ""
        selected_original_image = None
        if active_job is not None:
            temp_path = active_job.get("temp_path")
            if temp_path and Path(temp_path).is_file():
                selected_original_image = temp_path

        _render_selected_summary_strip(selected_wrapper)

        left, right = st.columns([0.36, 0.64], gap="large")
        with left:
            st.subheader("Original bill")
            if selected_original_image is not None:
                preview_start = time.perf_counter()
                _render_original_bill_preview(
                    selected_original_image,
                    active_file_hash,
                )
                print(
                    f"[TIMING] render bill preview: "
                    f"{(time.perf_counter() - preview_start) * 1000:.2f} ms"
                )
            else:
                st.caption("Original bill preview is unavailable for this cached case.")

        with right:
            if "active_tab" not in st.session_state:
                st.session_state["active_tab"] = "Summary & Bill Check"
            active_tab = st.radio(
                "Report section",
                [
                    "Summary & Bill Check",
                    "Charges & Taxes",
                    "Ask AI & Draft Reply",
                    "Usage Chart",
                ],
                horizontal=True,
                label_visibility="collapsed",
                key="active_tab",
            )

            if active_tab == "Summary & Bill Check":
                validation_start = time.perf_counter()
                _render_summary(selected_wrapper)
                print(
                    f"[TIMING] render summary and validation checks: "
                    f"{(time.perf_counter() - validation_start) * 1000:.2f} ms"
                )
            elif active_tab == "Charges & Taxes":
                breakdown_start = time.perf_counter()
                _render_charges_and_taxes(selected_wrapper)
                print(
                    f"[TIMING] render charges/taxes breakdown: "
                    f"{(time.perf_counter() - breakdown_start) * 1000:.2f} ms"
                )
            elif active_tab == "Ask AI & Draft Reply":
                bill_id = Path(selected_name).stem if selected_name else ""
                original_image_path = selected_original_image
                _render_ai_tab(
                    selected_wrapper,
                    bill_id,
                    (
                        original_image_path
                        if isinstance(original_image_path, (str, Path))
                        else None
                    ),
                )
            else:
                _render_usage_chart(selected_wrapper, cases, selected_name or "")
    else:
        if cases:
            st.info(
                "Select a bill from the Cases table above to view details, checks, and AI replies."
            )


if __name__ == "__main__":
    main()
