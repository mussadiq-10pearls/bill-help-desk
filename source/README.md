# Bill Helpdesk Assistant

The Bill Helpdesk Assistant is a Streamlit application for reviewing Pakistani electricity bills. It uses local `rapidocr-onnxruntime` OCR, pure-Python Bill Checks and metrics, optional OpenAI text Q&A with `gpt-6-luna`, and English-only UI, answers, and draft replies.

When `API_KEY` is absent, the app automatically enters offline preview mode: it uses JSON files under `.cache/` and local precomputed answers without crashing. OCR and all Bill Checks remain API-key-free.

## Python 3.12 Setup

Run all setup commands from the project root, where `source/` is located.

### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r source\requirements.txt
Copy-Item source\.env.example source\.env
cd source
python -m streamlit run app.py
```

If PowerShell blocks virtual-environment activation, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### macOS / Linux

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r source/requirements.txt
cp source/.env.example source/.env
cd source
python -m streamlit run app.py
```

The exact startup command in both platforms is:

```text
python -m streamlit run app.py
```

Run this command from `source/`. For offline preview, leave `API_KEY` blank in `source/.env`. Optional OpenAI settings can be set with placeholder-free environment-variable names:

```text
MODEL_PROVIDER=openai
TEXT_MODEL=gpt-6-luna
API_KEY=
CACHE_DIR=.cache
```

## First-Run OCR Models

`rapidocr-onnxruntime` downloads its small model weights automatically on the first OCR run. This is a local dependency download; no API key or paid invoice/OCR API is required.

## Batch CSV Generation

On application startup, CSV generation runs automatically **once per Streamlit session** when a default bills folder and both Level 1/Level 2 templates are available. The app checks `test/bills`, `source/test/bills`, `bills`, and `source/bills`, and looks for templates under `test/csv`, `templates`, or `source/templates`. It then writes `output/level1.csv` and `output/level2.csv`.

You can run it again at any time from the sidebar with **Generate CSVs**.

You can also generate the CSV files manually from `source/`:

```bash
python run_batch.py ../test/bills --template-dir ../test/csv --output-dir ../output
```

The command writes `../output/level1.csv` and `../output/level2.csv`. If the bills and templates are placed elsewhere, pass `--bills-folder`, `--template-dir`, and `--output-dir` with the appropriate paths.

## CSV Validation

From `source/`, validate the generated files:

```bash
python validate_submission.py
```

The validator checks 10 Level 1 rows, 120 Level 2 rows, valid single-line JSON, exact required columns, template row order, and no empty answer cells.

## Architecture / Design Decisions

- `core/extractor.py` owns SHA-256 cache lookup, local OCR, and extraction fallback.
- `core/checks.py` performs all four Bill Checks with a 1 PKR/unit tolerance.
- `core/qa.py` precomputes metrics and answers Q&A in English.
- `core/csv_io.py` preserves CSV templates and writes strict UTF-8 output.
- `app.py` provides a split-screen Streamlit helpdesk with uploads, filters, case selection, bill details, charts, and draft replies.
- Batch CLI processing and the Streamlit UI share the same `core/` modules.

## Known Limitations

- OCR quality depends on image clarity, orientation, glare, and redactions.
- Missing or unreadable printed values are retained as `null` rather than guessed.
- Offline extraction and fallback answers require valid `.cache/<sha256>.json` files for cached cases.
- Optional text-model failures or rate limits fall back to the precomputed English answer text.
- User-uploaded files may require OCR/model processing time on the first run.

## AI Usage Disclosure

GitHub Copilot Agent Mode was used to implement and verify this project. OpenAI text generation is optional and is used only for configured text parsing and batched English Q&A. OCR is performed locally. No API key is committed, hardcoded, or required for offline preview.
