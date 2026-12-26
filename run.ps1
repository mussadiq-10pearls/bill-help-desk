param(
    [Parameter(Position = 0)]
    [ValidateSet("setup", "run", "test", "validate")]
    [string]$Task = "run"
)

switch ($Task) {
    "setup" {
        python -m pip install --upgrade pip
        python -m pip install -r requirements.txt pytest
        if (-not (Test-Path "source\.env")) {
            Copy-Item "source\.env.example" "source\.env"
        }
    }
    "run" {
        streamlit run source/app.py
    }
    "test" {
        pytest tests/
    }
    "validate" {
        python source/validate_submission.py --level1-template test/csv/level1.csv --level2-template test/csv/level2.csv
    }
}