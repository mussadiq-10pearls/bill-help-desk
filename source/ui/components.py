"""Streamlit components for the Bill Helpdesk Assistant UI."""

from __future__ import annotations

import html
import json
import os
import uuid
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from core.qa import answer_all_questions, draft_reply, get_last_llm_error
from core.extractor import sha256_image
from core.schemas import ExtractionWrapper
from ui.helpers import (
    _batch_generate,
    _cached_bill_check,
    _cached_precompute_metrics,
    _case_status,
    _display_number,
    _find_default_bills_folder,
    _find_original_image,
    _find_template,
    _get_cached_ocr_engine,
    _level1,
    _status_badge,
)
from ui.jobs import (
    BackgroundJobManager,
    _cache_preview_bytes,
    _enqueue_uploaded_cases,
    get_background_job_manager,
)
from ui.styles import inject_styles

SOURCE_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = SOURCE_DIR.parent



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


def _start_csv_generation(bills_folder: str) -> None:
    st.session_state["csv_generation_running"] = True
    st.session_state["csv_generation_status"] = "Generating CSV..."
    st.session_state["csv_generation_kind"] = "info"
    st.session_state["csv_generation_folder"] = bills_folder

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
    usage_by_month: dict[str, float] = {}
    for month, units in wrapper.usage_history.items():
        if isinstance(month, str) and units is not None:
            try:
                usage_by_month[month] = float(units)
            except (TypeError, ValueError):
                pass
    for entry in wrapper.history:
        if entry.month and entry.units is not None:
            usage_by_month[entry.month] = float(entry.units)

    usage_rows = [
        {"Month": month, "Units": units}
        for month, units in sorted(usage_by_month.items())
        if month.strip() and units >= 0
    ]
    usage_data = pd.DataFrame(usage_rows, columns=["Month", "Units"])
    usage_encoding = alt.Chart(usage_data).encode(
        x=alt.X(
            "Month:N",
            title="Month",
            sort=sorted(usage_by_month),
            axis=alt.Axis(labelAngle=-35, labelColor="#94A3B8"),
        ),
        y=alt.Y(
            "Units:Q",
            title="Units Used",
            axis=alt.Axis(labelColor="#94A3B8", gridColor="#334155"),
        ),
        tooltip=[
            alt.Tooltip("Month:N"),
            alt.Tooltip("Units:Q"),
        ],
    )
    usage_chart = (
        usage_encoding.mark_line(color="#38BDF8", strokeWidth=2.5)
        + usage_encoding.mark_point(color="#38BDF8", filled=True, size=55)
    ).properties(
        title="Units Used per Month",
        height=260,
    )
    usage_chart = usage_chart.configure_view(stroke=None).configure(
        background="transparent"
    )
    st.altair_chart(usage_chart, use_container_width=True)


def render_app() -> None:
    session_id = st.session_state.setdefault("session_id", uuid.uuid4().hex)
    st.session_state.setdefault("active_file_hash", None)
    st.session_state.setdefault("active_batch_hashes", set())
    st.session_state.setdefault("csv_generation_status", None)
    st.session_state.setdefault("csv_generation_kind", None)
    st.session_state.setdefault("csv_generation_running", False)
    job_manager = get_background_job_manager()
    _get_cached_ocr_engine()
    inject_styles()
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
        csv_generation_running = bool(
            st.session_state.get("csv_generation_running", False)
        )
        st.button(
            "Generate CSVs",
            use_container_width=True,
            disabled=csv_generation_running,
            on_click=_start_csv_generation,
            args=(bills_folder,),
            key="generate_csvs_button",
        )

        csv_status = st.session_state.get("csv_generation_status")
        csv_status_kind = st.session_state.get("csv_generation_kind")
        if csv_status_kind == "success" and csv_status:
            st.sidebar.success(csv_status)
        elif csv_status_kind == "error" and csv_status:
            st.sidebar.error(csv_status)
        elif csv_generation_running and csv_status:
            st.sidebar.info(csv_status)

        if csv_generation_running:
            try:
                with st.spinner("Generating CSV..."):
                    success = _batch_generate(
                        st.session_state.get("csv_generation_folder", bills_folder)
                    )
                if success:
                    st.session_state["csv_generation_status"] = (
                        "Done - CSV files generated successfully."
                    )
                    st.session_state["csv_generation_kind"] = "success"
                else:
                    st.session_state["csv_generation_status"] = (
                        "CSV generation failed. Check the folder and try again."
                    )
                    st.session_state["csv_generation_kind"] = "error"
            except Exception as exc:
                st.session_state["csv_generation_status"] = (
                    f"CSV generation failed: {exc}"
                )
                st.session_state["csv_generation_kind"] = "error"
            finally:
                st.session_state["csv_generation_running"] = False
                st.rerun(scope="app")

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
        active_job = job_manager.get_job(session_id, active_file_hash)
        if (
            active_job is not None
            and active_job["status"] == "ready"
            and active_job["result"] is not None
        ):
            selected_name = active_job["filename"]
            selected_wrapper = active_job["result"]

    if selected_wrapper is not None:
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
                _render_original_bill_preview(
                    selected_original_image,
                    active_file_hash,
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
                _render_summary(selected_wrapper)
            elif active_tab == "Charges & Taxes":
                _render_charges_and_taxes(selected_wrapper)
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
