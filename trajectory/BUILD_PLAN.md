# BUILD_PLAN.md — Challenge 002: Bill Helpdesk Assistant

A step-by-step, token-efficient build guide designed for **GitHub Copilot Agent Mode** (or any VS Code AI assistant).  
Every phase is broken into small, verifiable tasks so you stay organized, avoid costly rewrites, and deliver a **zero-hassle app** that reviewers can run effortlessly.

---

## 1. Tech Stack & Tools (Zero-Hassle, Reviewer-Friendly)

| Layer | Tool / Package | Why We Chose It |
| :--- | :--- | :--- |
| **Language** | Python 3.12 | Clean typing, fast prototyping, universally installed |
| **UI Framework** | `streamlit` | Instant split-screen helpdesk dashboard with zero frontend build step |
| **Image Preprocessing** | `pillow` + `opencv-python-headless` | Auto-deskew tilted photos & boost contrast (no Linux GUI crashes) |
| **Local OCR (No API Key)** | `rapidocr-onnxruntime` | Lightweight ONNX port of PaddleOCR (~15 MB wheel, no `paddlepaddle` install hell), outputs text + `(x, y)` bounding boxes |
| **Schema Validation** | `pydantic` | Guarantees exact Level 1 JSON keys, types, and `null` handling |
| **Optional LLM Layer** | `openai` | Only used for text-based structured parsing / Level 2 Q&A phrasing when `API_KEY` is provided in `.env`; OCR remains local |
| **Resilience** | `python-dotenv` + `tenacity` | Safe env loading, retry with exponential backoff, SHA-256 disk caching |
| **Offline Preview Mode** | Built-in `.cache/` JSON fallback | If a reviewer has no `API_KEY`, the app still works immediately on cached sample/test bills |
| **Coding Assistant** | GitHub Copilot Pro (Agent Mode) | Scaffolds each module cleanly using `#SPEC.md` and `#BUILD_PLAN.md` |

> **Language Rule:** All outputs (`level1.csv`, `level2.csv`, UI, and draft replies) are **English only**.

---

## 2. Target Project Structure

```text
your-submission/
├── output/
│   ├── level1.csv              # 10 rows: bill_id, json (single-line JSON)
│   └── level2.csv              # 120 rows: bill_id, question_id, question, answer
├── source/
│   ├── app.py                  # Streamlit split-screen helpdesk UI
│   ├── run_batch.py            # CLI: reads bills + templates -> output/*.csv
│   ├── validate_submission.py  # Verifies CSV row counts, JSON validity & no empty cells
│   ├── core/
│   │   ├── schemas.py          # Pydantic models (Level 1 + internal history/MF)
│   │   ├── preprocess.py       # Pillow / OpenCV deskew & contrast enhancement
│   │   ├── ocr.py              # rapidocr-onnxruntime wrapper + line-by-line box sorting
│   │   ├── extractor.py        # Level 1 JSON extraction + caching + offline fallback
│   │   ├── checks.py           # Pure-Python 4-point Bill Check & case status
│   │   ├── qa.py               # Python pre-computed metrics + Level 2 Q&A + English draft reply
│   │   └── csv_io.py           # Strict UTF-8 CSV reader/writer
│   ├── .cache/                 # Pre-cached JSON results (enables zero-key reviewer demo)
│   ├── requirements.txt        # Pinned package==x.y.z
│   ├── .env.example            # Template with placeholders only (no real keys!)
│   ├── SPEC.md                 # Reference specification
│   └── README.md               # Setup, run commands, AI usage disclosure
├── trajectory/                 # Saved Copilot prompts, chats & runtime prompts (keys removed)
└── demo/
    └── demo.mp4                # Optional 2-3 minute walkthrough video
```

---

## 3. Step-by-Step Build Phases

Start a **fresh Copilot Agent Mode chat** for each phase to save credits and keep context crisp.

### Phase 0: Environment & Scaffolding (30 min)
- [ ] Create the folder structure above inside `source/`.
- [ ] Create a virtual environment (`python -m venv .venv`) and activate it.
- [ ] Place `SPEC.md` and `BUILD_PLAN.md` in `source/`.
- [ ] Create `.gitignore` ignoring `.venv/`, `.env`, `__pycache__/`, and `*.pyc`.

**Copilot Prompt (Phase 0):**
> Read `#BUILD_PLAN.md`. Create the empty folder layout under `source/`, a `.gitignore`, a pinned `requirements.txt` (using `streamlit`, `pydantic`, `pillow`, `opencv-python-headless`, `rapidocr-onnxruntime`, `python-dotenv`, `tenacity`), and `.env.example` with placeholders for `MODEL_PROVIDER`, `TEXT_MODEL`, `API_KEY`, and `CACHE_DIR`.

---

### Phase 1: Schemas, Preprocessing & Local OCR (2 hrs)
- [ ] Build `core/schemas.py` with exact Level 1 Pydantic models (all fields present, `null` allowed, no PII) plus an internal wrapper storing `multiplying_factor` and `history`.
- [ ] Build `core/preprocess.py` to auto-orient/deskew tilted phone photos and improve contrast for faded scans.
- [ ] Build `core/ocr.py` using `rapidocr-onnxruntime` to extract text + bounding boxes, then sort boxes top-to-bottom, left-to-right into clean readable lines.
- [ ] **Checkpoint:** Run `core/ocr.py` on one training bill (e.g., `KESC_0008.png`) and confirm it prints readable rows without needing any API key.

**Copilot Prompt (Phase 1):**
> Read `#SPEC.md` and `#BUILD_PLAN.md`. Implement `core/schemas.py`, `core/preprocess.py`, and `core/ocr.py` using `rapidocr-onnxruntime` and `opencv-python-headless`. Include clear error handling if an image is unreadable.

---

### Phase 2: Level 1 Extraction + Disk Caching (2–3 hrs)
- [ ] Build `core/extractor.py` that:
  1. Computes the image SHA-256 hash and checks `.cache/<hash>.json` first.
  2. Runs preprocessing + local OCR (`core/ocr.py`).
  3. Parses OCR text into the exact Level 1 Pydantic schema (mapping `KESC_*` → `"provider": "KE"`, credits like `38209CR` → `-38209`, dates to `YYYY-MM-DD`, redacted/missing fields → `null`).
  4. Saves the validated result to `.cache/<hash>.json`.
- [ ] **Checkpoint:** Test on all 5 training bills (`IESCO_0004`, `KESC_0004`, `KESC_0008`, `LESCO_0005`, `LESCO_0006`) and visually verify every number against the images.

**Copilot Prompt (Phase 2):**
> Read `#SPEC.md`. Implement `core/extractor.py` with SHA-256 disk caching in `.cache/`. Use OCR output from `core/ocr.py`, enforce the exact `core/schemas.py` model, never invent missing/redacted values (`null` only), and support an offline cached fallback if no `API_KEY` is configured.

---

### Phase 3: Pure-Python Bill Check & Level 2 Q&A (2–3 hrs)
- [ ] Build `core/checks.py` with the 4 required checks (`± PKR 1` tolerance):
  1. **Units:** `(current_reading - previous_reading) * (multiplying_factor or 1)` vs `units_consumed`
  2. **Charges:** `sum(charges)` vs `total_charges`
  3. **Taxes:** `sum(taxes)` vs `total_taxes`
  4. **Current bill:** `total_charges + total_taxes` vs `current_bill`
- [ ] Return `Match`, `Doesn't match`, or `Can't check` (with reason) + neutral staff wording. Never mutate Level 1 values.
- [ ] Set Case Status: `Needs review` if any check is `Doesn't match` or if `due_date` / `payable_within_due_date` is `null`; otherwise `Ready`.
- [ ] Build `core/qa.py`:
  - Pre-compute exact metrics in Python (cost/unit with & without taxes, tax %, late surcharge diff, history deltas).
  - Answer Level 2 questions strictly in English using only bill data, showing figures used and labeling estimates.
  - Provide `draft_reply(question, answer)` returning a short, polite, editable English message.
- [ ] **Checkpoint:** Run `checks.py` and `qa.py` on `KESC_0008` and compare against the sample answers in Section 6.2 of the guide.

**Copilot Prompt (Phase 3):**
> Read `#SPEC.md`. Implement `core/checks.py` (pure Python, `±1` tolerance, never mutates Level 1 values) and `core/qa.py` (Python pre-computed metrics, strictly bill-grounded English Q&A, and a polite editable English draft reply generator).

---

### Phase 4: CSV Exporter, Batch CLI & Validator (1–2 hrs)
- [ ] Build `core/csv_io.py` using Python's built-in `csv` module (`UTF-8`, `newline=""`).
  - `level1.csv`: single-line JSON (`json.dumps(obj, separators=(",", ":"))`).
  - `level2.csv`: exact original template columns, row order, `bill_id`, `question_id`, `question`.
- [ ] Build `run_batch.py` to process a bills folder + template CSVs and output `output/level1.csv` and `output/level2.csv`.
- [ ] Build `validate_submission.py` to check:
  - `level1.csv` has exactly **10 rows**, valid JSON in every cell, exact required keys, no empty cells.
  - `level2.csv` has exactly **120 rows**, exact template order, no empty answers.
- [ ] **Checkpoint:** Run `python run_batch.py` then `python validate_submission.py` and confirm **0 errors**.

**Copilot Prompt (Phase 4):**
> Read `#SPEC.md`. Implement `core/csv_io.py`, `run_batch.py`, and `validate_submission.py`. Keep original CSV headers and row order strictly unchanged and enforce single-line JSON inside `level1.csv`.

---

### Phase 5: Streamlit Helpdesk App (`app.py`) (3–4 hrs)
- [ ] Build a clean split-screen layout in `app.py` reusing `core/` directly:
  - **Sidebar / Top:** Multi-bill image upload, status/provider filter, and a **"Generate CSVs"** button.
  - **Left Panel:** Original bill image viewer + selectable case list table (`provider`, `bill_month`, `payable_within_due_date`, `due_date`, `status`).
  - **Right Panel (Tabs):**
    1. **Summary & Bill Check** (key amounts, dates, readings, 4 check badges + neutral explanations)
    2. **Charges & Taxes** (clean itemized tables)
    3. **Ask AI & Draft Reply** (customer question input → Level 2 answer → editable English draft reply with copy button)
    4. **Usage Chart** (bar chart of consumption history if extracted)
- [ ] Add friendly **offline preview banner** when `API_KEY` is missing so reviewers can test immediately.
- [ ] Add clear error messages for unreadable images or API/model failures.

**Copilot Prompt (Phase 5):**
> Read `#SPEC.md`. Implement `app.py` using Streamlit with a split-screen helpdesk UI reusing `core/`. Include multi-bill upload, case list with status/provider filters, bill check badges, itemized tables, Ask AI + editable English draft reply, usage chart, batch CSV generation button, and a friendly offline preview mode when no `API_KEY` is set.

---

### Phase 6: Final QA, Docs, Trajectory & Demo (2–3 hrs)
- [ ] Test a fresh install from scratch using only the commands in `source/README.md`.
- [ ] Confirm `source/README.md` includes: Python version, exact setup/run commands, batch CSV command, AI usage disclosure section, design decisions & known limitations.
- [ ] Verify `.env.example` has placeholders only (delete any real `.env` before zipping or committing).
- [ ] Save your Copilot chats, `SPEC.md`, `BUILD_PLAN.md`, and runtime prompts into `trajectory/` (strip any API keys first).
- [ ] Record a tight **2–3 minute `demo/demo.mp4`** showing startup, multi-bill upload, Bill Check (`Ready` & `Needs review`), Q&A, draft reply, and CSV generation.
- [ ] Submit via `app-challenge.10pearls.com/submit` (public GitHub repo or ZIP under 50 MB).

---

## 4. Suggested 4-Day Schedule

| Day | Focus | Target Done |
| :--- | :--- | :--- |
| **Day 1 (Today)** | Phases 0, 1 & 2 | Local OCR + Level 1 extraction working on 5 training bills |
| **Day 2** | Phases 3 & 4 | Bill checks, Level 2 Q&A, valid `level1.csv` & `level2.csv` |
| **Day 3** | Phase 5 | Full Streamlit split-screen helpdesk UI + offline preview mode |
| **Day 4** | Phase 6 | Clean README, `trajectory/`, `demo.mp4`, final submission |