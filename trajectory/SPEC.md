# SPEC.md — Challenge 002: Bill Helpdesk Assistant

## 1. Goal & Architecture
Build an AI-powered helpdesk assistant for Pakistani electricity bills (KE, LESCO, IESCO) using **Python 3.12 + Streamlit**.
The CLI batch exporter and the Streamlit UI MUST share the exact same `core/` modules.

### Folder Layout
```text
source/
├── app.py                  # Streamlit split-screen helpdesk UI
├── run_batch.py            # CLI: reads test/bills + templates -> output/level1.csv & level2.csv
├── validate_submission.py  # Checks CSV row counts, JSON validity, no empty cells
├── core/
│   ├── schemas.py          # Pydantic models for Level 1 & internal extraction
│   ├── preprocess.py       # Pillow/OpenCV deskew + contrast enhancement
│   ├── ocr.py              # rapidocr-onnxruntime wrapper + line-by-line box sorting
│   ├── extractor.py        # Level 1 JSON extraction + SHA-256 cache + offline fallback
│   ├── checks.py           # Pure-Python 4-point Bill Check & case status
│   ├── qa.py               # Python pre-computed metrics + Level 2 Q&A + English draft reply
│   └── csv_io.py           # Strict UTF-8 CSV writer
├── .cache/                 # Pre-cached JSON results (enables zero-key reviewer preview)
├── requirements.txt        # Pinned package==x.y.z
├── .env.example
└── README.md
```

## 2. Environment Variables (`.env`)
- `MODEL_PROVIDER` (optional, e.g., `openai`)
- `TEXT_MODEL` (optional, e.g., `gpt-6-luna`)
- `API_KEY` (placeholder in `.env.example`, never hardcoded; optional for offline preview mode)
- `CACHE_DIR` (default: `.cache`)

## 3. OCR & Offline Preview Rules (`core/ocr.py`, `core/extractor.py`)
- Use **`rapidocr-onnxruntime`** + **`opencv-python-headless`** for local, API-key-free OCR with `(x, y)` bounding-box sorting into clean lines. Do NOT use `paddlepaddle`, `torch`, or prohibited invoice APIs (Textract, Azure Invoice, Mindee).
- Always compute the image SHA-256 hash and check `.cache/<hash>.json` before calling any LLM.
- **Zero-Key Offline Preview Mode:** If `API_KEY` is missing in `.env`, the app must NOT crash. Display a friendly banner and fall back to cached JSON results in `.cache/` so reviewers can immediately explore cases, bill checks, Q&A, and draft replies.

## 4. Level 1 JSON Schema (`core/schemas.py`)
Every key MUST exist. Use JSON `null` for missing/blank/redacted (grey-boxed)/unreadable values; `[]` for empty lists. Numbers are raw floats/ints (no `Rs.`, commas). Credits/subsidies are negative (`38209CR` -> `-38209`). Dates: `YYYY-MM-DD` (or `YYYY-MM` for `bill_month`). **NO personal identifiers** (names, addresses, CNIC, account/ref/consumer/meter numbers).

```json
{
  "provider": "KE | LESCO | IESCO",
  "tariff": "string | null",
  "sanctioned_load_kw": "number | null",
  "bill_month": "YYYY-MM | null",
  "reading_date": "YYYY-MM-DD | null",
  "issue_date": "YYYY-MM-DD | null",
  "due_date": "YYYY-MM-DD | null",
  "previous_reading": "number | null",
  "current_reading": "number | null",
  "units_consumed": "number | null",
  "charges": [
    {
      "type": "energy | fixed | fpa | quarterly_adjustment | surcharge | meter_rent | subsidy | other",
      "amount": "number"
    }
  ],
  "total_charges": "number | null",
  "taxes": [
    {
      "type": "gst | electricity_duty | income_tax | municipal_tax | other_tax",
      "amount": "number"
    }
  ],
  "total_taxes": "number | null",
  "current_bill": "number | null",
  "arrears": "number | null",
  "payable_within_due_date": "number | null",
  "payable_after_due_date": "number | null"
}
```

### Extraction Rules
- Filename `KESC_*` maps to `"provider": "KE"`.
- Extract values **as printed**; do not recalculate, round, or correct.
- Skip blank lines and `0` lines in `charges`/`taxes`; keep duplicate types as separate entries.
- Classify `charges` vs `taxes` by the **section** printed on the bill, not the line name. If only a combined tax total is printed, set `"taxes": []` and put the value in `"total_taxes"`.
- If multiple late amounts appear, use the highest for `payable_after_due_date`.
- **Internal Sidecar (NOT in `level1.csv`):** Also extract `multiplying_factor` (number or null) and `history` (`[{"month": "YYYY-MM", "units": number}]`) into an internal wrapper object for `checks.py`, `qa.py`, and the UI chart.

## 5. Pure-Python Bill Check (`core/checks.py`)
Never let the LLM do math. Never mutate Level 1 values. Tolerance: `<= 1.0 PKR` (or `<= 1` unit). Return `Match`, `Doesn't match`, or `Can't check` (with reason if null/missing) plus compared values:
1. **Units:** `(current_reading - previous_reading) * (multiplying_factor or 1)` vs `units_consumed`.
2. **Charges:** `sum(c.amount for c in charges)` vs `total_charges`.
3. **Taxes:** `sum(t.amount for t in taxes)` vs `total_taxes`.
4. **Current bill:** `total_charges + total_taxes` vs `current_bill`.

**Case Status:** `Needs review` if ANY check is `Doesn't match`, OR if `due_date` or `payable_within_due_date` is `null`. Otherwise `Ready`. Word mismatches neutrally ("Please review—possible misread or unlisted line").

## 6. Level 2 Q&A Rules (`core/qa.py`)
- Pre-compute in Python and pass to prompt: `charges_sum`, `taxes_sum`, `cost_per_unit_incl_tax`, `cost_per_unit_excl_tax`, `tax_share_pct`, `late_surcharge_diff` (`payable_after_due_date - payable_within_due_date`), and month-over-month deltas from `history`.
- When using an LLM, batch all 12 questions per bill into **1 call** returning structured JSON `{question_id: answer}` to stay under rate limits.
- Ground strictly in the bill (no outside tariff rates). Show the exact numbers used. Label estimates explicitly. If data is missing, state so. **English only.** No PII.
- Draft Reply: turn any Level 2 answer into a short, polite, editable **English** message.

## 7. CSV Output Rules (`core/csv_io.py`)
- Read from supplied templates, preserve exact column names, row order, `bill_id`, `question_id`, and `question`.
- UTF-8, `newline=""`, Python `csv.writer` (doubles quotes automatically).
- `level1.csv`: 10 rows. Single-line JSON (`json.dumps(obj, separators=(",", ":"))`), no empty `json` cells.
- `level2.csv`: 120 rows (10 bills x 12 questions), no empty `answer` cells.

## 8. Streamlit App (`app.py`)
Required features:
1. Multi-bill image upload + original image preview.
2. Case list table: `provider`, `bill_month`, `payable_within_due_date`, `due_date`, `status` (with filter by status/provider).
3. Split-screen detail tabs: **Summary & Bill Check** | **Charges & Taxes** | **Ask AI & Draft Reply** | **Usage Chart**.
4. Button to run batch generation for a folder -> outputs `level1.csv` & `level2.csv`.
5. Clear UI error states (unreadable image, missing `API_KEY` with offline preview fallback, rate limit/model errors).

## 9. Non-Functional Rules
- No hardcoded API keys or `.env` commits.
- No prebuilt invoice APIs (Textract, Azure Invoice, Mindee).
- Cache extraction results in `.cache/<sha256>.json` to avoid redundant calls.