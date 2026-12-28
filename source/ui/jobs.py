"""Background jobs and uploaded-file handling for the Streamlit UI."""

from __future__ import annotations

import io
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import streamlit as st
from PIL import Image, UnidentifiedImageError

from core.extractor import sha256_image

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

            from core.ocr import lines_to_text, ocr_image, ocr_image_raw

            with self.ocr_lock:
                merged_lines = ocr_image(temp_path)
                raw_lines = ocr_image_raw(temp_path)
                text = lines_to_text(merged_lines)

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
