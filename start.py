import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.resolve()
VENV_DIR = ROOT / ".venv"
REQ_FILE = ROOT / "requirements.txt"
APP_FILE = ROOT / "source" / "app.py"
STAMP_FILE = VENV_DIR / ".deps_installed"
ENV_FILE = ROOT / "source" / ".env"
ENV_EXAMPLE_FILE = ROOT / "source" / ".env.example"


def get_venv_bin(name: str) -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / f"{name}.exe"
    return VENV_DIR / "bin" / name


def ensure_env_file() -> None:
    if ENV_FILE.exists():
        return
    if ENV_EXAMPLE_FILE.exists():
        shutil.copy2(ENV_EXAMPLE_FILE, ENV_FILE)
        print(
            "Created source/.env from source/.env.example (add your OPENAI_API_KEY there if needed)."
        )
    else:
        print(f"Warning: {ENV_EXAMPLE_FILE} not found.")


def ensure_venv() -> bool:
    if not VENV_DIR.exists():
        print("Creating virtual environment (.venv)...")
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV_DIR)])
        return True
    return False


def ensure_deps(is_new: bool) -> None:
    if is_new or not STAMP_FILE.exists():
        python = str(get_venv_bin("python"))
        print("Installing dependencies...")
        subprocess.check_call([python, "-m", "pip", "install", "--upgrade", "pip"])
        subprocess.check_call([python, "-m", "pip", "install", "-r", str(REQ_FILE)])
        STAMP_FILE.touch()


def main() -> None:
    ensure_env_file()
    is_new = ensure_venv()
    ensure_deps(is_new)

    streamlit = str(get_venv_bin("streamlit"))
    print("Starting Bill Helpdesk Assistant... (Press Ctrl+C to stop)")
    try:
        subprocess.check_call([streamlit, "run", str(APP_FILE)], cwd=str(ROOT))
    except KeyboardInterrupt:
        print("\nApp stopped.")


if __name__ == "__main__":
    main()
