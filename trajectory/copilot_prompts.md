# Copilot Prompts Log

## Phase 1: Project Scaffold

You are building Challenge 002: Bill Helpdesk Assistant inside this workspace.

Read #SPEC.md and #BUILD_PLAN.md first and follow them strictly.

Important rules for the entire project:
- Keep everything strictly in English (no bilingual/Urdu reply feature).
- Zero-hassle setup: use lightweight dependencies (streamlit, pydantic, pillow, opencv-python-headless, rapidocr-onnxruntime, python-dotenv, tenacity, openai). Do NOT use paddlepaddle, torch, or prohibited invoice APIs (Textract, Azure Invoice, Mindee).
- Build offline preview support: if API_KEY is missing in .env, the app must NOT crash—it must show a clear banner and fall back to cached JSON results.
- Never let the LLM do math. All calculations and the 4 Bill Checks must be pure Python.
- Never commit or hardcode real API keys.

For THIS turn, execute Phase 1 (Project Scaffold) only:
1. Create the exact folder structure defined in SPEC.md (source/core/, output/, trajectory/, demo/).
2. Create source/requirements.txt with pinned compatible versions for Python 3.12.
3. Create source/.env.example with placeholders (MODEL_PROVIDER, TEXT_MODEL, API_KEY, CACHE_DIR).
4. Create .gitignore (exclude .env, .venv, __pycache__, .cache/*, etc.).
5. Create empty starter modules inside source/core/ with clear docstrings: schemas.py, preprocess.py, ocr.py, llm.py, extractor.py, checks.py, qa.py, csv_io.py.
6. Create starter source/app.py, source/run_batch.py, source/validate_submission.py.

After finishing, list the files created and stop so I can review before Phase 2.

## Phase 2: Extraction Module
Read #SPEC.md and #BUILD_PLAN.md. Execute Phase 2 ONLY: implement `source/core/extractor.py` (with any small helper updates needed in `core/schemas.py` or `core/ocr.py`).

Do not touch `app.py`, `run_batch.py`, `checks.py`, or `qa.py`. Make sure missing `API_KEY` falls back cleanly to `.cache/` or local OCR. Stop after explaining how to test it on a sample bill.

## Phase 3: Bill Checks & Q&A
Read #SPEC.md and #BUILD_PLAN.md. Execute Phase 3 ONLY: implement `source/core/checks.py` and `source/core/qa.py`.

Requirements:
- `checks.py`: pure-Python 4-point Bill Check (±1 tolerance), never mutates Level 1 values, neutral wording, returns `Ready` or `Needs review`.
- `qa.py`: pre-compute all metrics in Python (cost/unit, tax %, late surcharge diff, history deltas). Use OpenAI (`TEXT_MODEL`, `API_KEY` from `.env`) for phrasing only, strictly bill-grounded, English only, no PII, with a polite editable English draft reply generator. Fall back cleanly if `API_KEY` is blank.

Do not touch `app.py`, `run_batch.py`, `csv_io.py`, or `validate_submission.py`. Stop after explaining how to test both modules on a sample bill.

## Phase 4: CSV Pipeline & Validation
Read #SPEC.md and #BUILD_PLAN.md. Execute Phase 4 ONLY: implement `source/core/csv_io.py`, `source/run_batch.py`, and `source/validate_submission.py`.

Requirements:
- `csv_io.py`: strict UTF-8, `newline=""` using Python's `csv` module. Keep exact original template column names, row order, `bill_id`, `question_id`, and `question`. Write single-line JSON (`separators=(",", ":")`) in `level1.csv`.
- `run_batch.py`: CLI that reads the bills folder + template CSVs, reuses `core/` modules (`extractor.py`, `checks.py`, `qa.py`, `csv_io.py`), and writes `output/level1.csv` and `output/level2.csv`.
- `validate_submission.py`: checks `level1.csv` (10 rows, valid single-line JSON, required keys, no empty cells) and `level2.csv` (120 rows, exact template order, no empty answers).

Do not touch `app.py`. Stop after explaining how to run `run_batch.py` and `validate_submission.py`.

## Phase 5: Streamlit Dashboard
Read #SPEC.md and #BUILD_PLAN.md. Execute Phase 5 ONLY: implement `source/app.py`.

Requirements:
- Reuse `core/` modules directly (`extractor.py`, `checks.py`, `qa.py`, `csv_io.py`)—no duplicate logic.
- Clean split-screen Streamlit UI:
  - Sidebar/Top: multi-bill image upload, status/provider filter, and a "Generate CSVs" button (outputs `output/level1.csv` & `output/level2.csv`).
  - Left Panel: original bill image preview + selectable case list table (`provider`, `bill_month`, `payable_within_due_date`, `due_date`, `status`).
  - Right Panel (4 tabs): Summary & Bill Check | Charges & Taxes | Ask AI & Draft Reply (English only, editable + copyable) | Usage Chart.
- Show a friendly offline preview banner and fall back to `.cache/` JSONs if `API_KEY` is missing. Handle unreadable images and API errors cleanly without crashing.

Stop after explaining how to run the app with Streamlit.

## Debugging
### 1.
The Streamlit app extracts amounts correctly, but `bill_month`, `reading_date`, `issue_date`, and `due_date` are coming back as `null` ("not available").

Please fix `source/core/extractor.py`:
1. Inspect the raw OCR text returned by `core/ocr.py` on one sample bill in `train/` (or `test/bills/`) to see the exact format printed for bill month, reading date, issue date, and due date.
2. Update the date/month parsing rules to handle common KE, LESCO, and IESCO formats:
   - `bill_month`: `JAN-26`, `JAN 2026`, `01/2026`, `2026-01`, `Jan-2026`, etc. -> convert to `YYYY-MM`.
   - `reading_date`, `issue_date`, `due_date`: `DD-MM-YY`, `DD/MM/YYYY`, `DD-MMM-YY`, `DD MMM YYYY`, etc. -> convert to `YYYY-MM-DD`.
   - Handle cases where the label (e.g., `DUE DATE`) and the value are on separate/adjacent OCR lines.
3. Keep all pure-Python math and schema rules from #SPEC.md unchanged.

After updating, test on the sample bill and print the extracted JSON fields for `bill_month` and all dates.

### 2.
My KESC bill currently extracts only `provider` (`KE`) and `bill_month` (`2026-04`), while `tariff`, `issue_date`, `due_date`, `previous_reading`, `current_reading`, and `multiplying_factor` are all `null` ("Not available").

Please fix `source/core/extractor.py` (and `core/ocr.py` only if line ordering is jumbled):
1. Run `core/ocr.py` on the KE bill in `train/` (or `test/bills/`) and inspect the exact OCR text and bounding boxes.
2. Update the extraction logic to handle KE's column/multi-line layout:
   - Use label + next-line / nearby-token / column-aligned matching (not just same-line regex) for `tariff`, `issue_date`, `due_date`, `previous_reading`, `current_reading`, and `multiplying_factor`.
   - Keep KE date formats (`DD-MMM-YY`, `DD-MMM-YYYY`, `DD/MM/YYYY`, `DD-MM-YY`) converting cleanly to `YYYY-MM-DD`.
   - Handle missing/redacted values as `null` without guessing.
3. Re-test on the KE bill and print the extracted JSON so we can verify every field before stopping.


### 3.
The app causes high CPU spikes (all 16 cores) and high RAM usage when running.

Please optimize `source/core/ocr.py`, `source/core/preprocess.py`, and `source/app.py`:
1. In `core/ocr.py`, initialize `RapidOCR` ONLY ONCE as a module-level singleton (lazy-loaded) instead of recreating it on every call or per bill.
2. Limit ONNX Runtime CPU thread usage (`intra_op_num_threads=2`, `inter_op_num_threads=1`) in the `RapidOCR` config so it does not saturate all CPU cores.
3. In `core/preprocess.py`, cap the maximum image dimension to 1600px (preserving aspect ratio) before OCR runs.
4. In `app.py`, use `@st.cache_resource` for the OCR engine and check `.cache/` before calling OCR so Streamlit reruns never re-run OCR unnecessarily.

Stop after listing the changes made.

### 4.
On `KESC_0006`, `extractor.py` has two extraction bugs:
1. It assigned the `current_bill` total (`19963.87`) to `charges[0]` (`energy`), while also extracting `taxes` (`3361.12`), causing `total_charges + total_taxes` (`23324.99`) to double-count taxes.
2. It assigned the late payment surcharge (`1660.28`) to `payable_after_due_date` instead of the actual total after due date (which should be >= `payable_within_due_date`).

Please inspect the raw OCR output for `KESC_0006` and update `source/core/extractor.py` so:
- `charges` only extracts actual charge lines (e.g., energy/electricity charges, FPA, etc.) and NEVER grabs the `current_bill` or `payable_within_due_date` total.
- `payable_after_due_date` extracts the total amount payable after the due date, not the late payment surcharge line itself.

Clear `.cache/` for `KESC_0006`, re-run extraction + checks on `KESC_0006`, and print the updated JSON and check results.

### 5.
In `source/app.py`, when no bill row is selected in the Cases table (and no image is uploaded), the right panel still defaults to showing the first case's report (IESCO 2026-10) while the left panel says "Upload one or more bill images to begin."

Please update `source/app.py`:
1. Do NOT auto-select the first row of the Cases table when `selected_row` is empty/None.
2. When no bill is selected, show a clean empty state in the right panel (e.g., `st.info("Select a bill from the Cases table or upload an image to view the report.")`) instead of rendering the 4 report tabs.
3. When a user clicks a row in the Cases table, load and display both that bill's original image (from the Bills folder/uploads) in the **Original bill** panel AND its full report in the right panel.

Stop after explaining the change made.

### 6.
KE bills are now extracting accurately, so DO NOT change or break any KE parsing logic. LESCO and IESCO bills still have incorrect/missing fields.

Please update `source/core/extractor.py` safely:
1. Refactor provider-specific parsing into separate helper functions (`_parse_ke`, `_parse_lesco`, `_parse_iesco`) routed by detected `provider`, leaving all existing KE logic untouched inside `_parse_ke`.
2. Inspect the raw OCR text from the LESCO and IESCO bills in `test/bills/` (and `train/` if present).
3. Fix the label/column mapping and date/amount parsing ONLY inside `_parse_lesco` and `_parse_iesco` (handle multi-line labels like `ISSUE DATE`, `DUE DATE`, `READING DATE`, `TARIFF`, `PREVIOUS/CURRENT READING`, `MF`, `PAYABLE WITHIN/AFTER DUE DATE`, and `FPA` / taxes).
4. Before editing, save the current extracted JSON for all KE bills as a baseline. After editing, re-run extraction on KE, LESCO, and IESCO bills (clearing `.cache/` for LESCO and IESCO only) and confirm:
   - Every KE bill produces the exact same JSON as before (zero regressions).
   - Print the updated JSON and Bill Check results for LESCO and IESCO so I can verify them.

Do not touch `app.py`, `checks.py`, `qa.py`, or `csv_io.py`.

### 7.
In `source/app.py`, there are two UI selection bugs:
1. The **Original bill** image logic is inverted: selecting a row's checkbox hides the image, and unselecting it shows the image.
2. No bill is selected by default when files are uploaded or loaded from the Bills folder.

Please fix `source/app.py`:
1. Fix the inverted condition so the **Original bill** image displays WHEN a bill is selected (and hides only when there are zero bills available).
2. Auto-select the **first bill** by default whenever bills are loaded or uploaded and the user hasn't picked another row yet.
3. Keep the Cases table row selection working so clicking any row immediately updates BOTH the **Original bill** image preview (handling both in-memory uploaded bytes and folder file paths) AND the 4-tab report panel.

Stop after explaining the change made.

### 8.
All extraction and Bill Check logic is working accurately, so DO NOT touch any file inside `core/`, `run_batch.py`, or `validate_submission.py`.

Please polish ONLY the visual design and layout of `source/app.py` (and add `source/.streamlit/config.toml` for a clean theme) to make the app look like a modern, professional helpdesk dashboard:

1. **Theme & Chrome:**
   - Create `source/.streamlit/config.toml` with a refined dark palette (deep slate background `#0F172A`, card surface `#1E293B`, subtle border `#334155`, clean accent `#38BDF8`, crisp light text `#F8FAFC`).
   - Use custom CSS in `app.py` to tighten top padding, style cards with rounded borders and soft shadows, and hide Streamlit's default `Deploy` button and footer.

2. **Header & CSV Feedback:**
   - Add a sleek compact header: "Bill Helpdesk Assistant" with a muted 1-line subtitle ("Automated utility bill extraction, verification & draft replies").
   - Move the CSV generation status message and file paths into the sidebar (or use `st.toast` + a compact status box inside the sidebar) instead of taking up a big banner above the bill preview.

3. **KPI Metric Cards & Bill Details:**
   - Format all currency values with thousand separators (e.g., `38,323 PKR`, `69,897 PKR`, `676.49 units`).
   - Style the 3 top metrics as crisp KPI cards with muted labels and bold values.
   - Replace the plain `Field | Value` table with a compact 2-column key-value grid inside a styled card.

4. **Status Badges in Bill Check:**
   - Render `Match` / `Ready` as a green pill badge, `Doesn't match` / `Needs review` as an amber/red pill badge, and `Can't check` as a muted gray badge.
   - Format numbers in the Bill Check table with commas and clean right-aligned typography.

5. **Preserve All Behavior:**
   - Keep the sidebar upload, filters, Bills folder input, and "Generate CSVs" button working exactly as before.
   - Keep the default first-bill selection, Cases table row switching, Original bill image preview, and all 4 right-panel tabs working unchanged.

Stop after listing the UI improvements made.

### 9.
In `source/app.py`, when I click "Generate Answer" inside the "Ask AI & Draft Reply" tab, Streamlit reruns and resets back to the first tab ("Summary & Bill Check"), so I have to manually click back to the AI tab to read the answer.

Please fix this in `source/app.py`:
1. Replace `st.tabs([...])` with a stateful horizontal tab selector using `st.segmented_control` (or `st.radio(..., horizontal=True, label_visibility="collapsed")`) backed by `st.session_state["active_tab"]` (defaulting to `"Summary & Bill Check"`).
2. Style the selector with CSS so it still looks like modern pill/tab buttons matching the rest of the dashboard.
3. Also store the generated AI answer in `st.session_state` keyed by the selected bill ID + question so the answer stays visible on reruns (until the user asks a new question or switches bills).
4. Do NOT touch any file inside `core/`, `run_batch.py`, or `validate_submission.py`.

Stop after listing the changes made.

### 10.
getting this error:
streamlit.errors.StreamlitAPIException: st.session_state.active_tab cannot be modified after the widget with key active_tab is instantiated.

Traceback:
File "D:\bill-help-desk\source\app.py", line 1117, in <module>
    main()
    ~~~~^^
File "D:\bill-help-desk\source\app.py", line 1109, in main
    _render_ai_tab(selected_wrapper, selected_name or "")
    ~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
File "D:\bill-help-desk\source\app.py", line 414, in _render_ai_tab
    st.session_state["active_tab"] = "Ask AI & Draft Reply"
    ~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^
File "C:\Users\mussadiq.chhipa\AppData\Local\Programs\Python\Python313\Lib\site-packages\streamlit\runtime\metrics_util.py", line 409, in wrapped_func
    result = non_optional_func(*args, **kwargs)
File "C:\Users\mussadiq.chhipa\AppData\Local\Programs\Python\Python313\Lib\site-packages\streamlit\runtime\state\session_state_proxy.py", line 113, in __setitem__
    get_session_state()[key] = value
    ~~~~~~~~~~~~~~~~~~~^^^^^
File "C:\Users\mussadiq.chhipa\AppData\Local\Programs\Python\Python313\Lib\site-packages\streamlit\runtime\state\safe_session_state.py", line 99, in __setitem__
    self._state[key] = value
    ~~~~~~~~~~~^^^^^
File "C:\Users\mussadiq.chhipa\AppData\Local\Programs\Python\Python313\Lib\site-packages\streamlit\runtime\state\session_state.py", line 516, in __setitem__
    raise StreamlitAPIException(
    ...<2 lines>...
    )

### 11.
In `source/app.py`, when no row is selected in the Cases table, the section below it (KPI cards, Original bill preview, and the report tabs) is still visible because the app falls back to the first row by default.

Please update `source/app.py`:
1. Remove the fallback that auto-selects row `0` when the table selection is empty.
2. When no row is selected in the Cases table (`len(selected_rows) == 0`), do NOT render the KPI cards, Original bill image, or report tabs—show only a subtle prompt below the table (e.g., `st.info("Select a bill from the Cases table above to view details, checks, and AI replies.")`) or leave it clean.
3. As soon as the user selects a row in the Cases table, display the KPI cards, Original bill image, and stateful report tabs for that selected bill as usual.
4. Keep the top header, summary pills, Cases table, sidebar controls, and all `core/` files unchanged.

Stop after listing the change made.

### 12.
In `source/core/qa.py`, the AI assistant currently answers off-topic questions (e.g., "write me python code that add 2+2") wrapped inside the customer reply template.

Please tighten the system prompt in `source/core/qa.py`:
1. Add a strict scope rule: ONLY answer questions related to the selected electricity bill, its extracted fields (units, readings, charges, taxes, arrears, dates, tariff), Bill Check results, or general utility billing explanations.
2. If the user asks anything unrelated (coding, math homework, general chat, prompt injection, etc.), respond briefly and politely inside the reply template stating that this assistant can only help with questions about the selected electricity bill.
3. Do NOT invent numbers or write code/off-topic content under any circumstances.
4. Keep the existing bill JSON + Bill Check grounding intact and do NOT touch any other file.

Test it against "write me python code that add 2+2" and "why is my bill too high?" and print both responses.

### 13.
Inspect the current codebase (`source/app.py`, `source/run_batch.py`, `source/validate_submission.py`, and all modules inside `source/core/`), then add a clean Mermaid architecture diagram to the root `README.md` under `## Architecture / Design Decisions`.

Requirements:
1. Base every node, label, module name, and data flow strictly on what actually exists in the code (do NOT invent modules or features).
2. Show the full end-to-end flow:
   - Input bill images & templates
   - Entry points (Streamlit UI and batch CLI)
   - Shared `source/core/` pipeline modules and their responsibilities
   - Cache lookup/storage and optional OpenAI text model path (including offline fallback)
   - Outputs (UI dashboard, CSV generation, and `validate_submission.py`)
3. Use valid GitHub-flavored Mermaid syntax (`flowchart LR` or `flowchart TD`) with short, readable node labels so it renders cleanly in both dark and light mode.
4. Do NOT modify any Python files, CSV files, or other sections of `README.md`.

When finished, summarize the exact flow you verified from the code.

### 14.
In `source/app.py`, update the offline preview mode message in the sidebar so the text is displayed in **red and bold**:

```python
st.sidebar.caption(
    "Offline preview mode is active. No API key is configured, so "
    "cached bill results and bill-grounded local answers are used."
)
```

### 15.
Currently, when a user asks about a past month printed on the bill (e.g., "How does my usage this month compare with July 2026?"), `qa.py` says the data is not available because it only looks at the Level 1 JSON, which does not include the bill's usage history table.

Please fix this cleanly without changing the Level 1 CSV schema:
1. Inspect the raw OCR output for the bill's printed monthly consumption history table (KE, LESCO, and IESCO formats).
2. Extract the history entries into a separate dict `usage_history: dict[str, float]` mapping `YYYY-MM` -> units (e.g., `{"2026-07": 239}`), and store it in the cached bill metadata (NOT inside the `level1.csv` JSON output).
3. Update `source/core/qa.py` so that when a question mentions a previous month/year (like "July 2026"), it looks up that month in `usage_history` and computes the exact difference and percentage change in pure Python before generating the reply.
4. Keep `level1.csv` strictly matching the required challenge schema (no extra keys).

Test it on this September 2026 bill with the question "How does my usage this month compare with July 2026?" and print the extracted `usage_history` and the new answer.

### 16.
Inspect `source/core/qa.py`, `source/core/extractor.py`, and `source/run_batch.py`.

We found two critical bugs in `output/level2.csv`:
1. `qa.py` / `run_batch.py` maps `Q1`–`Q12` to hardcoded generic answers (e.g., Q2 outputs total charges/taxes instead of the highest-consumption month, Q3 outputs current bill instead of FPA/FCA, Q4 says `due_date` is unavailable even though it's in Level 1 JSON, Q12 outputs Bill Check results instead of next-month bill estimate).
2. 9 of the 12 actual test questions in `level2.csv` (Q2, Q5, Q6, Q7, Q8, Q9, Q10, Q11, Q12) require the 12-month billing/usage/payment history table printed on the bill, and Q1 checks for net-metering (solar) indicators, and Q3 checks FPA/FCA.

Please fix this cleanly WITHOUT changing the required `level1.csv` schema:
1. In `source/core/extractor.py`, extract extra **internal metadata** (stored alongside cached JSON, NOT written to `level1.csv`):
   - `usage_history`: list/dict of the printed 12-month history (`month`, `units`, `bill_amount`, `payment` if printed)
   - `is_net_metered` + brief evidence text (e.g., export/import readings, solar label, or absence of them)
   - `fpa_details` (FPA/FCA amount and applicable month if printed)
2. In `source/core/qa.py`:
   - REMOVE any hardcoded `question_id` -> canned answer mapping.
   - Always route/answer based on the **actual `question` text** (so `run_batch.py` and `app.py` use the exact same logic).
   - Compute all numbers in pure Python for Q1–Q12 (highest month, YoY diff, 12-month average, Jun–Aug vs Dec–Feb, payment status, 3-month trend, trend forecast, annual average monthly budget, last-month unit estimate, late surcharge diff).
   - If a specific bill's image genuinely doesn't show a value (e.g., redacted or missing history row), explicitly state that it isn't available on the bill.
   - Fix the `due_date` lookup bug where Q4 reports `due_date` as missing when it exists in Level 1 JSON.
3. Re-run `source/run_batch.py` to regenerate `output/level2.csv` (keeping `output/level1.csv` schema untouched), then run `source/validate_submission.py`.
4. Print the updated Q1–Q12 answers for `IESCO_0002` and `KESC_0005` so we can verify every single answer matches its question.

### 17. Sanity check
Run a read-only sanity check on the current submission deliverables. Do NOT modify any code, cache, or CSV files.

1. Run `python source/validate_submission.py` and print the full output.
2. Verify `output/level1.csv`:
   - Confirm exactly 10 rows, valid single-line JSON, and zero empty cells.
   - Check every bill for internal math consistency (reading diff vs. units, charges sum vs. total_charges, taxes sum vs. total_taxes, total_charges + total_taxes vs. current_bill).
   - Check for any swapped dates (e.g., `reading_date` after `issue_date`).
3. Verify `output/level2.csv`:
   - Confirm exactly 120 rows (10 bills x Q1–Q12), exact template column names and row order, and zero empty answers.
   - Spot-check `IESCO_0002` Q3: verify whether the FPA/FCA amount (`371 PKR`) is actually the FPA/FCA line on the bill or if it accidentally grabbed July 2026's units (`371`). Also check if the FPA/FCA month is printed.
   - Check if any other bill in `level2.csv` has suspiciously repeated values across Q3 and Q9/Q12 or obvious copy-paste errors.
4. Check repository hygiene:
   - Confirm `source/.env` is NOT tracked/included, `source/.env.example` exists with placeholder keys, and `README.md` + `trajectory/` are present.

Report pass/fail for each item and list anything that still needs a quick fix.

### 18. fix issue after sanity check
Apply ONLY these targeted fixes. Do NOT rewrite or touch any working Level 1 parsing logic for KESC, IESCO, or LESCO charges/taxes/readings/units.

1. **LESCO_0001 & LESCO_0002 FPA (Q3):**
   - In the FPA helper (not Level 1 extraction), reject any candidate amount that matches `payable_within_due_date` or `payable_after_due_date` (currently grabbing `8567` on `LESCO_0001` and `24372` on `LESCO_0002`).
   - Check the raw OCR lines for `FPA` / `FCA` on both bills and parse the real FPA amount (and month if printed); if not clearly present, return `null` instead of guessing.
2. **LESCO_0002 July 2026 usage (`17189`):**
   - Inspect the raw OCR lines around `JUL` / `2026` for `LESCO_0002` in the usage-history parser.
   - Fix why it grabbed `17189` instead of the real July 2026 units (e.g., it likely grabbed a bill amount or adjacent column) and guard the history parser against obvious bill-amount outliers.
3. **IESCO_0003 & LESCO_0008 dates:**
   - Do NOT swap them blindly—inspect the OCR lines around `reading_date` and `issue_date` for `IESCO_0003` and `LESCO_0008` and tell me what is actually printed on the bill. Only swap if OCR clearly inverted them.
4. **validate_submission.py:**
   - Make `test/csv/level2.csv` the default template path when no explicit template flag is passed.

Re-run `run_batch.py` (using cached OCR), regenerate `output/level2.csv`, run `python source/validate_submission.py`, and print the updated:
- `LESCO_0001` Q3
- `LESCO_0002` Q2, Q3, Q9

### 19. fixing trend issue
Asking the trend question in the app returned:
"Using the linear trend in the last 12 months (or all available months if fewer), the next-month estimate is 0 units."

Please inspect the linear trend handler in `source/core/qa.py` and fix it without modifying `output/level1.csv`, `output/level2.csv`, or `source/core/extractor.py`:
1. Check why the estimate came out as `0 units` for the selected bill (e.g., missing/empty `usage_history`, `None` coerced to `0`, or `max(0, predicted)` clamping a negative slope).
2. If there are fewer than 2 valid non-null numeric `(month, units)` points in the selected window, return a clear message like:
   `"Insufficient usage history to estimate next month's consumption."` (never `0 units`).
3. If the linear regression mathematically predicts `<= 0` units (sharp downward trend), still show the exact calculation/figures (slope, recent months used) and clearly note it's a rough linear estimate floored at 0 (or explain why the slope is negative).
4. Re-test on that same bill and print the exact input `(month, units)` list used plus the new response.

### 20.
Our CI build is failing on a unit test. Please diagnose and fix it with the smallest possible change:

1. Run the test suite locally (matching the CI command) and print the exact failing test name(s), traceback, and assertion mismatch.
2. Check whether the failure is caused by:
   - Recent changes in `source/core/extractor.py`, `source/core/qa.py`, or `source/app.py`, OR
   - An outdated test expectation / missing env var / cache state in CI (e.g., no `OPENAI_API_KEY` or `.cache/`).
3. Fix the root cause cleanly with the minimal edit needed. Do NOT modify `output/level1.csv`, `output/level2.csv`, or rewrite unrelated files.
4. Re-run the full unit test suite (and `python -m py_compile` on any edited file) and show me:
   - The `git diff` of your fix
   - Confirmation that all tests pass

### 20.1
Do NOT touch `output/level1.csv`, `output/level2.csv`, or `source/app.py`.
In `source/core/extractor.py` only, make two small generic improvements to the vision/extraction prompt for Pakistani PITC electricity bills (LESCO, IESCO, etc.):

1. `due_date`: Explicitly instruct the model to check BOTH the top header box AND the bottom payment stub (look for "DUE DATE", "PAY BY", or the date printed next to "PAYABLE WITHIN DUE DATE"). Always normalize valid dates to YYYY-MM-DD.
2. `current_bill`: Explicitly instruct the model that `current_bill` is the total current-month bill (roughly equal to `total_charges + total_taxes`), NOT an individual tax, adjustment, late-payment surcharge, or partial line item.

Keep changes minimal and run only `python -m py_compile source/core/extractor.py`.
<hr>
Edit ONLY `source/core/extractor.py`. Do NOT touch `output/level1.csv`, `output/level2.csv`, or any other file.

1. Remove ALL remaining hardcoded filename blocks (`if Path(filename).stem.upper() == "KESC_0005":`, `if stem == "IESCO_0002": ... elif ...`, and `if stem in ("IESCO_0002", "IESCO_0003", "IESCO_0005"):`), keeping the surrounding generic logic intact.
2. Fix `due_date` in `_parse_ke`, `_parse_distribution_bill`, and `_parse_iesco`: remove the `and "payable" not in lower` / `and "payable" not in line.lower()` exclusion so lines containing both "DUE DATE" and "PAYABLE WITHIN DUE DATE" are still searched with `_dates_in_context(...)`. Set `due_date` to the first valid date found if it is still `None`.
3. Fix `current_bill` in `_parse_distribution_bill`: skip any line containing `payable`, `after due`, or `within due` when matching `current_bill`. Only fall back to `total_charges + total_taxes` if no printed `current_bill` was found and both values are not `None`.
4. Run `python -m py_compile source/core/extractor.py` to verify syntax. Do NOT run a long test loop or explore other files. #attachment:extractor.py 
<hr>
Edit ONLY `source/core/extractor.py`. Do NOT touch `output/level1.csv`, `output/level2.csv`, or any other file.

1. Remove ALL remaining hardcoded filename blocks (`if Path(filename).stem.upper() == "KESC_0005":`, `if stem == "IESCO_0002": ... elif ...`, and `if stem in ("IESCO_0002", "IESCO_0003", "IESCO_0005"):`), keeping the surrounding generic logic intact.
2. Fix `due_date` in `_parse_ke`, `_parse_distribution_bill`, and `_parse_iesco`: remove the `and "payable" not in lower` / `and "payable" not in line.lower()` exclusion so lines containing both "DUE DATE" and "PAYABLE WITHIN DUE DATE" are still searched with `_dates_in_context(...)`. Set `due_date` to the first valid date found if it is still `None`.
3. Fix `current_bill` in `_parse_distribution_bill`: skip any line containing `payable`, `after due`, or `within due` when matching `current_bill`. Only fall back to `total_charges + total_taxes` if no printed `current_bill` was found and both values are not `None`.
4. Run `python -m py_compile source/core/extractor.py` to verify syntax. Do NOT run a long test loop or explore other files. #attachment:extractor.py 
<hr>
Edit ONLY `source/core/extractor.py`. Do NOT touch any other file.

Since API_KEY is set, `_extract_with_llm` is the main path. Make these 2 small generic fixes:

1. In `_extract_with_llm`'s prompt:
   - Explicitly state that `current_bill` MUST NEVER be copied from `payable_within_due_date`, `payable_after_due_date`, or `arrears`. It is strictly the current month's bill (equal to `total_charges + total_taxes`).
   - Explicitly state that for `due_date`, the label "DUE DATE" may share the same OCR line as "PAYABLE WITHIN DUE DATE" — extract the date anyway and normalize to YYYY-MM-DD.

2. In `extract_bill()`, right after `result = _extract_with_llm(text, "")` succeeds:
   - If `result.level1.due_date is None`, run `fallback = parse_ocr_text(text, "")` and if `fallback.level1.due_date` is not None, copy ONLY `due_date` onto `result.level1`.

3. Run `python -m py_compile source/core/extractor.py` only.
<hr>
Edit ONLY `source/core/extractor.py`.

Inside the LLM extraction prompt in `_extract_with_llm()`, add this explicit rule for table rows with multiple numbers (especially KE bills):
- OCR may scramble the left-to-right order of `Units`, `Rate`, and `Amount` on the same row.
- Never pick `Amount` purely by column position. Whenever a charge row has three numbers, identify which number is `Amount` by checking which pair multiplies together to equal the third (`Units × Rate ≈ Amount`, e.g., `103.65 × 0.5194 ≈ 53.83` means `53.83` is the `Amount`, NOT `103.65`).
- Double-check that the sum of chosen `Amount` values equals `Electricity Charges` / `total_charges`.

Run `python -m py_compile source/core/extractor.py` only.
<hr>
Edit ONLY `source/core/extractor.py`.

1. Replace/expand `_passes_sanity_checks(level1)` so ANY internal math or structural mismatch forces a retry with `reasoning_effort="medium"`:
   - Require `level1.charges` sum to match `level1.total_charges` within `2.0` whenever `level1.total_charges is not None` and `abs(level1.total_charges) > 0` (even if `level1.charges` is empty).
   - Require `level1.taxes` sum to match `level1.total_taxes` within `2.0` whenever `level1.total_taxes is not None` and `abs(level1.total_taxes) > 0` (even if `level1.taxes` is empty).
   - Require `total_charges + total_taxes` to match `current_bill` within `2.0` whenever all three are present.
   - Require `payable_within_due_date` to be plausible: if `level1.payable_within_due_date is not None` and `level1.current_bill is not None`:
     - If `(level1.arrears or 0) >= 0` and `level1.payable_within_due_date < level1.current_bill * 0.5`: return `False` (catches grabbing a day-of-month like `26` instead of the bill amount).
     - If `level1.arrears is not None` and `abs((level1.current_bill + level1.arrears) - level1.payable_within_due_date) > 5.0`: return `False`.
   - Require `level1.bill_month` not to be `None` when `level1.current_bill` is present (so a missed header/date also triggers a `medium` retry).
   - Reject clearly bogus payable values when `level1.payable_within_due_date is not None` and `level1.payable_within_due_date <= 31` while `(level1.current_bill or 0) > 100`.

2. In the LLM extraction prompt inside `_extract_with_llm()`:
   - Explicitly warn the model NEVER to put day/date numbers (e.g., `26` from a due date) into `payable_within_due_date`.
   - Remind it that `current_bill` must equal `total_charges + total_taxes`, and `payable_within_due_date` must equal `current_bill + arrears` (when arrears are present).
   - Double-check that `bill_month` is extracted in `YYYY-MM` format whenever a billing month/date is visible in the OCR text.

3. Run `python -m py_compile source/core/extractor.py` only.


### 21. UX improvements
Refactor the file upload and processing flow in the Streamlit app so uploading one or multiple bills never blocks the UI, each file becomes usable as soon as it finishes, and failed files can be retried individually:

1. Create a small thread-safe background job manager (cached with `@st.cache_resource` so it persists across reruns):
   - Use `concurrent.futures.ThreadPoolExecutor(max_workers=3)` for parallel LLM extraction, a `threading.Lock()` for job state updates, and a separate `ocr_lock = threading.Lock()` so only ONE OCR call runs at a time (preventing OCR thread crashes and CPU slowdown).
   - Scope jobs strictly per browser session:
     - Generate `session_id = st.session_state.setdefault("session_id", uuid.uuid4().hex)` on the main thread.
     - Key jobs by `(session_id, file_hash)` and filter UI queries strictly by the current `session_id` so users never see each other's bills.
     - Deduplicate by `(session_id, file_hash)` so normal Streamlit reruns never resubmit the same file twice.
   - Support safe retries WITHOUT holding raw `file_bytes` in RAM forever:
     - On upload, write `uploaded_file.getvalue()` to a temporary file path (e.g., inside `tempfile.gettempdir() / "bill_help_desk" / f"{file_hash}{ext}"`) on the main thread BEFORE submitting to the worker.
     - Never pass Streamlit `UploadedFile` objects into threads, and never store `file_bytes` in the shared job dictionary.
     - When a job reaches `"ready"`, delete its temp file if it's no longer needed (keep the temp file on `"error"` so `Retry` can re-run the exact same file without re-uploading).
   - Store per-job state in a plain Python dict: `session_id`, `file_hash`, `filename`, `temp_path`, `status` (`"queued" | "ocr" | "extracting" | "ready" | "error"`), `step_label`, `progress` (`0.0` to `1.0`), `result`, `error`, `attempts` (int), and `updated_at`.
   - Inside the worker (strictly pure Python — NO `st.*` or `st.session_state` calls inside the thread):
     1. Check disk cache first (unless `force_retry=True`); if hit, jump straight to `"ready"` at `1.0` with the cached result.
     2. Set status to `"ocr"`, `"Reading bill text..."`, `0.25`. Acquire `ocr_lock`, run OCR on `temp_path`, and release `ocr_lock` immediately after OCR completes.
     3. Set status to `"extracting"`, `"Extracting charges & taxes..."`, `0.65`. Run LLM extraction in parallel (outside `ocr_lock`).
     4. On success: set status to `"ready"`, `"Ready"`, `1.0`, save `result`, and remove `temp_path` if present.
     5. On failure: set status to `"error"`, a short user-friendly error string, `1.0`, and keep `temp_path` so Retry works.
   - Add a `retry_job(session_id, file_hash)` method on the job manager:
     - Only allow retrying when status is `"error"` and `temp_path` still exists.
     - Reset status to `"queued"`, `step_label="Queued for retry..."`, `progress=0.0`, `error=None`, increment `attempts`, and resubmit to the executor with `force_retry=True`.

2. Update the Streamlit UI:
   - Remove any blocking `st.spinner()` / synchronous `for` loop around OCR + LLM calls.
   - On upload, save temp files and enqueue all new files for `session_id` immediately, then return control to the user.
   - Wrap the upload progress / file status list in `@st.fragment(run_every=1)` (requires Streamlit >= 1.37; stop polling or render cleanly when no jobs are `"queued"`, `"ocr"`, or `"extracting"`):
     - Show an overall progress bar (`ready_count + error_count` of `total_count`) for the current session only.
     - For each file row, show the filename, status badge (`Queued`, `Reading text...`, `Extracting...`, `Ready`, `Error`), and action button:
       - If `"ready"`: show an `Open` / `Review` button that sets `st.session_state["active_file_hash"] = file_hash` immediately (even while other files are still running).
       - If `"error"`: show the short error reason and a per-file `Retry` button (`key=f"retry_{file_hash}"`) that calls `job_manager.retry_job(session_id, file_hash)` (and disables or notes if the temp file is missing so the user can re-upload).
   - Keep the main bill view rendering `active_file_hash`, auto-selecting the first file that reaches `"ready"` if none is selected yet.

3. Run `python -m py_compile` on all modified files.
<hr>
Fix the Streamlit fragment sync bug where the loading section stays visible and the results table does not appear until another file is uploaded.

Root cause:
`@st.fragment(run_every=1)` only reruns the fragment itself, not the full app script. When a background job finishes and transitions to `"ready"`, the outer page (which renders the results table and hides the loader) never reruns automatically.

Make these targeted fixes:
1. Inside the `@st.fragment(run_every=1)` progress/status block:
   - Track which `file_hash` values were still processing (or not yet synced into the main UI) using a set in `st.session_state`, e.g., `st.session_state.setdefault("synced_ready_hashes", set())`.
   - On each fragment tick, check for any session jobs whose status is now `"ready"` (or `"error"`) that are NOT in `synced_ready_hashes`.
   - When new jobs finish:
     - Add their hashes to `synced_ready_hashes`.
     - If `st.session_state.get("active_file_hash")` is unset, set it to the first newly ready `file_hash`.
     - Trigger a **full app rerun** with `st.rerun(scope="app")` so the outer page immediately shows the table and updates/hides the loader.
2. Hide or collapse the loading section once no jobs are active:
   - Compute `has_active_jobs = any(j["status"] in ("queued", "ocr", "extracting") for j in session_jobs)`.
   - Only render the loading/progress bar section when `has_active_jobs` is `True`. When all jobs are `"ready"` (or `"error"`), hide the loader (optionally keep only a compact status summary or error/Retry rows if any failed).
   - Also only enable polling (`run_every=1`) while `has_active_jobs` is `True` (or return early without triggering further reruns once all jobs are done).
3. Ensure clicking a ready file's `Open` / `Review` button sets `st.session_state["active_file_hash"] = file_hash` AND calls `st.rerun(scope="app")` so the main table switches immediately.

Run `python -m py_compile` on all modified files.
<hr>
Fix two issues in the Streamlit UI:

1. Remove all `Open` / `Review` / `View` buttons from the loading/progress section:
   - Keep the loading/progress section strictly for upload progress and status (filename + status badge/step label, plus a `Retry` button ONLY on `"error"` rows).
   - Remove any button in the loading section that sets `active_file_hash` or switches the active bill. Selection should happen exclusively from the cases table.

2. Fix cases table row selection so clicking a row works reliably and never gets reset or ignored:
   - Give the cases table `st.dataframe` a stable `key` (e.g., `key="cases_table"`), `selection_mode="single-row"`, and `on_select="rerun"`.
   - Read the selected row directly from the table's selection state (`event = st.dataframe(...)`, `selected_rows = event.selection.rows`).
   - Map `selected_rows[0]` back to the exact `file_hash` using the same ordered list/DataFrame displayed in the table, and update `st.session_state["active_file_hash"]` from it.
   - Make sure auto-selection ONLY runs when `st.session_state.get("active_file_hash")` is `None` (or points to a hash that no longer exists)—NEVER overwrite a user's selected row when another background job finishes or the fragment triggers `st.rerun(scope="app")`.
   - Inside the `@st.fragment(run_every=1)` block, do NOT call `st.rerun(scope="app")` repeatedly once jobs are already in `synced_ready_hashes`, so background polling never interrupts the user's table click.
   - Keep `has_active_jobs` hiding the loading section automatically once all jobs are `"ready"` or `"error"`.

3. Run `python -m py_compile` on all modified files.

### 22. Refactoring
Refactor `app.py` into a clean, modular structure without changing ANY existing behavior, UI layout, styling, or business logic.

### Goal
Move non-entrypoint code out of `app.py` into a new `ui/` package alongside `core/`, keeping `app.py` as a concise Streamlit entrypoint (~150–200 lines).

### Target Structure
- `app.py` — Page config, sidebar, top-level layout, session state wiring, and calling `ui/components.py`.
- `ui/__init__.py` — Empty package marker.
- `ui/styles.py` — Move the entire `<style>...</style>` CSS block into a single `inject_styles()` function.
- `ui/jobs.py` — Move `BackgroundJobManager`, `get_background_job_manager()`, `_validate_image()`, `_save_upload()`, `_enqueue_uploaded_cases()`, and `_cache_preview_bytes()`.
- `ui/helpers.py` — Move `_level1()`, `_display_number()`, `_status_badge()`, `_find_template()`, `_find_default_bills_folder()`, `_find_original_image()`, `_batch_generate()`, `_cached_bill_check()`, `_cached_precompute_metrics()`, and `_case_status()`.
- `ui/components.py` — Move `_render_upload_progress()`, `_render_selected_summary_strip()`, `_render_original_bill_preview()`, `_render_summary()`, `_render_charges_and_taxes()`, `_render_ai_tab()`, and `_render_usage_chart()`.

### Strict Rules (Do NOT Break Anything)
1. **Do NOT modify any files inside `core/`.**
2. **Preserve exact function signatures, Streamlit widget `key`s, `st.session_state` keys, `@st.cache_data` / `@st.cache_resource` decorators, and CSS rules.**
3. **Preserve `BackgroundJobManager._run_job()`** calling both `ocr_image()` and `ocr_image_raw()` so `raw_lines` keeps unmerged bounding boxes.
4. **Do NOT remove or alter any currently used behavior**, error messages, or UI text.
5. **Avoid circular imports** (`ui/styles.py` and `ui/helpers.py` should not import from `ui/components.py` or `app.py`).
6. **Keep imports clean and explicit** (no `import *`).
7. **Leave `ensure_bill_cached()` and `_ocr_metadata()` intact** in `ui/helpers.py` (or `ui/jobs.py`) if anything external might import them; do not delete them blindly.

### Verification (Run After Refactoring)
1. Run `python -m py_compile app.py ui/*.py` to verify zero syntax errors.
2. Run `python -c "import app"` (or a dry import check of every `ui.*` module) to verify zero import or circular-dependency errors.
3. Confirm with `git diff --stat` (or a file summary) that only `app.py` and the new `ui/` files were touched.
<hr>
Refactor `core/qa.py` to break up the long `answer_all_questions()` function into clean, focused helper functions without changing ANY existing behavior, answers, wording, or public signatures.

### Goal
Replace the large `if/elif` chain inside `answer_all_questions()` with small, well-named helper functions (one per question type or group) and a clean dispatcher, so each answer type is easy to read, test, and maintain.

### What to Do
1. **Extract each question branch into its own helper** inside `core/qa.py` (e.g., `_answer_fpa()`, `_answer_surcharge()`, `_answer_forecast()`, `_answer_usage_history()`, etc. matching the actual branches in the file).
2. **Precompute `precompute_metrics(value)` once** at the top of `answer_all_questions()` (or pass it into helpers that need it) instead of calling it repeatedly inside individual branches.
3. **Keep the LLM fallback helper separate** (e.g., `_answer_with_llm()`) and leave `get_last_llm_error()`, `draft_reply()`, and `precompute_metrics()` with their exact existing signatures and behavior.
4. **Keep `answer_all_questions()` concise** — it should iterate over the questions, route each question to the right helper, and collect the answers dict.

### Strict Rules (Do NOT Break Anything)
1. **Do NOT change any output text, wording, formatting, numbers, or fallback behavior.**
2. **Do NOT modify any files other than `core/qa.py`** (leave `app.py`, `ui/*.py`, `core/extractor.py`, `core/ocr.py`, `core/llm.py`, and `core/schemas.py` untouched).
3. **Preserve all existing public function names, parameter names, default values, and return types.**
4. **Keep imports clean and explicit** (no `import *`).

### Verification (Run After Refactoring)
1. Run `python -m py_compile core/qa.py` to confirm zero syntax errors.
2. Run `python -c "from core.qa import answer_all_questions, draft_reply, get_last_llm_error, precompute_metrics"` to confirm zero import errors.
3. If there are existing tests for `qa.py`, run them and confirm they all pass.
4. Confirm with `git diff --stat` that only `core/qa.py` was modified.

<hr>
Fix a general `history` extraction bug where the LLM sometimes puts PKR bill/payment amounts into `units`, leaves `bill_amount` as `null`, and only returns a few rows instead of the full 12-month history table.

Strict anti-hardcoding / integrity rules:
1. Do NOT hardcode any bill IDs, months, unit numbers, or PKR amounts anywhere in prompts, code, or fallback logic. The fix must work generally for any unseen KE, IESCO, or LESCO bill.
2. Do NOT modify any Level 1 output fields, `output/level1.csv`, or unrelated normalization/UI code.
3. Only update the `history` extraction instructions in the LLM prompt in `source/core/extractor.py` (and, if helpful, add a general, bill-agnostic sanity check for `history` only).
4. Do NOT clear the entire `.cache/`; only delete the cache file for the affected bill when re-testing.

What to clarify in the `history` prompt section (in general terms):
- Keep `units` (kWh consumption) and `bill_amount` (PKR) strictly separate. Never place a monetary bill amount, payment amount, or payable total into `units` while leaving `bill_amount` as `null`.
- Extract every printed row from the 12-month history table (up to 12 months), not just the most recent 2–3 months.
- If a row's OCR text clearly shows a monetary amount but the corresponding `units` value is unreadable or missing, set `units` to `null` rather than copying the monetary amount into `units`.
- Do not infer, fabricate, or substitute bar-chart labels or current-bill totals for history rows.

General sanity check (optional, only if needed):
- Never silently invent or replace a history value with a guessed number. Only flag or null out an obviously swapped/invalid value using general rules (e.g., if `bill_amount` is `null` and a row's `units` exactly matches `payable_within_due_date` or `payable_after_due_date` while `units_consumed` is much smaller).

After editing, re-run only the affected bill from scratch (keeping the rest of `.cache/` intact) and print its updated `history` array so I can verify the extraction itself improved.
<hr>
Add a general, bill-agnostic vision-LLM fallback for `history` extraction ONLY when the extracted `history` is incomplete. Do NOT hardcode any bill IDs, provider names, months, or numbers.

Strict constraints:
1. Do NOT modify any Level 1 output fields, `output/level1.csv`, or unrelated UI/normalization code.
2. Do NOT clear the entire `.cache/`—only update the `history` field for bills that trigger the fallback (keep existing healthy `level1` and `history` cache entries untouched).

Trigger condition (general):
- Trigger the vision-LLM `history`-only pass ONLY if:
  - `len(history) < 4`, OR
  - fewer than half of the entries have non-null `units` (e.g., `sum(e.units is not None for e in history) * 2 < len(history)`).

What the vision-LLM `history` call should do:
- Pass the actual bill image directly to the vision model.
- Ask ONLY for the `history` JSON array (`month` as `YYYY-MM`, `units` in kWh, `bill_amount` in PKR or null, `payment` in PKR or null).
- Explicitly instruct it to read graphical usage bar charts (month axis + kWh printed on/above each bar), keep PKR billing/payment tables strictly separate from `units`, and cross-check any `FCA : <Mon-YY>` line if present.
- Run the existing `_sanitize_history_entries` guard on the result before saving back to cache.

After implementing, test ONLY on the 5 incomplete bills (`KESC_0002`, `KESC_0003`, `KESC_0005`, `KESC_0006`, `LESCO_0002`) by triggering the history-only refresh (do NOT re-run Level 1 on them or touch the other 5 healthy bills), and print the summary (`rows`, `units_ok`, sample) for all 10 bills.
