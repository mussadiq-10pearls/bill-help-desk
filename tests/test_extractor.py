import sys
from pathlib import Path

SOURCE_DIR = Path(__file__).resolve().parents[1] / "source"
if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from core.extractor import (
    _extract_explicit_arrears,
    _normalize_sanctioned_load,
    parse_ocr_text,
)


def test_sanctioned_load_normalizes_ocr_decimal_errors():
    assert _normalize_sanctioned_load(33) == 3.3
    assert _normalize_sanctioned_load(3.3) == 3.3
    assert _normalize_sanctioned_load(None) is None


def test_explicit_arrears_excludes_fpa():
    assert _extract_explicit_arrears("FPA 371\nArrears 0")[0]
    assert _extract_explicit_arrears("FPA 371")[0] is False
    assert _extract_explicit_arrears("Arrears 0") == (True, 0)


def test_ke_ocr_extracts_sanctioned_load_decimal():
    parsed = parse_ocr_text(
        "Sanctioned Load 3 3 kW\nPrevious Reading 100\nPresent Reading 159\n",
        "KESC_TEST.png",
    )
    assert parsed.level1.sanctioned_load_kw == 3.3
