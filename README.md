![CI](https://github.com/mussadiq-10pearls/bill-help-desk/actions/workflows/ci.yml/badge.svg)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B.svg)
# Bill Helpdesk Assistant
## Demo

[Watch the demo video](./demo/demo.mp4)

What's shown (under 3 minutes):
- Starting the app from the terminal
- Uploading bills and viewing the case list and bill image
- Extracted Level 1 details, bill checks, and case status
- Live Q&A and a draft customer reply
- Generating `level1.csv` and `level2.csv`

The Bill Helpdesk Assistant is a Streamlit application for reviewing Pakistani electricity bills. It uses local `rapidocr-onnxruntime` OCR, pure-Python Bill Checks and metrics, optional OpenAI text Q&A with `gpt-6-luna`, and English-only UI, answers, and draft replies.

When both API key variables are absent, the app uses local OCR, cached JSON files when available, and bill-grounded precomputed answers. OCR and all Bill Checks remain API-key-free.

### Prerequisites
- **Python 3.12 or 3.13** (Python 3.15 is not yet supported by pre-built wheels for `onnxruntime`/OpenCV).

## Quick Start

From the project root, run:

Before running the script, copy [source/.env.example](source/.env.example) to `source/.env` and add your OpenAI API key:

Open `source/.env` and set `OPENAI_API_KEY` to your API key before starting the app.

```bash
python start.py
```

This cross-platform script creates `.venv` if needed, installs the project dependencies, creates `source/.env` from `source/.env.example` if needed, and starts the Streamlit app.

### Run with Docker (Optional — avoids Python version issues)
```bash
docker build -t bill-help-desk .
docker run --rm -p 8501:8501 --env-file source/.env bill-help-desk
```

## Manual Setup

### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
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
python -m pip install -r requirements.txt
cp source/.env.example source/.env
cd source
python -m streamlit run app.py
```

The exact startup command in both platforms is:

```text
python -m streamlit run app.py
```

Run this command from `source/`. For offline preview, leave both API key variables blank in `source/.env`. Optional OpenAI settings can be set with:

```text
MODEL_PROVIDER=openai
TEXT_MODEL=gpt-6-luna
OPENAI_API_KEY=
API_KEY=
CACHE_DIR=.cache
```

`OPENAI_API_KEY` is the primary key name. `API_KEY` is also accepted for compatibility.

---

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

From the project root, validate the generated files and use the included template explicitly:

```bash
python source/validate_submission.py \
  --level1-template test/csv/level1.csv \
  --level2-template test/csv/level2.csv
```

On Windows PowerShell, run the command on one line:

```powershell
python source/validate_submission.py --level1-template test/csv/level1.csv --level2-template test/csv/level2.csv
```

The validator checks 10 Level 1 rows, 120 Level 2 rows, valid single-line JSON, exact required columns, template row order, and no empty answer cells.

## Architecture / Design Decisions

```mermaid
flowchart TD
    Input["Bill images and CSV templates"]

    subgraph EntryPoints["Entry points"]
        UI["source/app.py<br/>Streamlit UI"]
        Batch["source/run_batch.py<br/>Batch CLI"]
    end

    subgraph Core["source/core pipeline"]
        Schemas["schemas.py<br/>Pydantic bill schema"]
        Preprocess["preprocess.py<br/>resize for OCR"]
        OCR["ocr.py<br/>RapidOCR text extraction"]
        Extractor["extractor.py<br/>SHA-256 extraction"]
        Cache[("CACHE_DIR<br/>SHA-256 JSON cache")]
        OpenAI["llm.py<br/>optional OpenAI text model"]
        LocalParser["provider parsers<br/>KE, LESCO, IESCO"]
        Checks["checks.py<br/>four Bill Checks"]
        QA["qa.py<br/>metrics, English Q&A<br/>& precomputed fallback"]
        CSV["csv_io.py<br/>template-preserving CSV"]
    end

    OutputUI["UI dashboard<br/>details, checks, charts, drafts"]
    OutputCSV["output/level1.csv<br/>output/level2.csv"]
    Validator["source/validate_submission.py<br/>submission validation"]

    Input --> UI
    Input --> Batch
    UI --> Extractor
    Batch --> Extractor

    Extractor -->|"SHA-256 lookup"| Cache
    Cache -->|"cached result"| Extractor
    Extractor --> Preprocess
    Preprocess --> OCR
    OCR -->|"OCR text"| Extractor
    Extractor -->|"API-key text parsing"| OpenAI
    OpenAI -->|"validated result"| Schemas
    Extractor -.->|"offline / no API key"| LocalParser
    LocalParser --> Schemas
    Schemas --> Extractor
    Extractor -->|"store result"| Cache

    Extractor --> Checks
    Extractor --> QA
    Batch -->|"12 Level 2 answers"| QA
    Batch -->|"run bill_check"| Checks
    Checks -->|"BILL_CHECK_JSON"| QA
    Checks -->|"1.0 shared tolerance"| OutputUI
    QA -->|"optional batched call"| OpenAI
    OpenAI -->|"text answers"| QA
    QA -->|"metrics, answers, draft replies"| OutputUI
    UI --> OutputUI

    Batch -->|"template and answer rows"| CSV
    CSV --> OutputCSV
    OutputCSV --> Validator
    CSV -->|"read and write helpers"| Validator
```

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

GitHub Copilot Agent Mode was used to implement, debug, and verify this project. All agent prompts and interaction histories are saved in the `trajectory/` folder.

OpenAI text generation is optional and is used only for configured text parsing and batched English Q&A. OCR is performed locally, and no API key is committed, hardcoded, or required for offline preview.

- **Pure-Python math & checks:** The LLM is never used for arithmetic, totals, or trend forecasting—all calculations run deterministically in Python.
- **Strict bill-grounding:** Answers are generated strictly from extracted bill data and computed metrics; missing values (such as unprinted bill-amount history) are never guessed.
- **Scope enforcement:** Politely refuses off-topic requests such as coding, unrelated math, or general questions.
- **Deterministic offline fallback:** Runs without crashing if `OPENAI_API_KEY` is missing or rate-limited.
- **Human verification:** Generated outputs (`output/level1.csv` with 10 rows, `output/level2.csv` with 120 rows), unit tests, and live Streamlit Q&A flows were manually reviewed without hand-editing the CSVs.