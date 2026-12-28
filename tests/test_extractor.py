import sys
from pathlib import Path

SOURCE_DIR = Path(__file__).resolve().parents[1] / "source"
if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from core.extractor import (
    _extract_explicit_arrears,
    _history_needs_fallback,
    _normalize_sanctioned_load,
    parse_ocr_text,
)

from core.schemas import HistoryEntry


def test_sanctioned_load_normalizes_ocr_decimal_errors():
    assert _normalize_sanctioned_load(33) == 33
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


def test_history_fallback_trigger_is_general():
    short_history = [HistoryEntry(month=f"2026-{month:02d}", units=100) for month in range(1, 4)]
    assert _history_needs_fallback(short_history)

    low_units = [
        HistoryEntry(month=f"2026-{month:02d}", units=(100 if month <= 2 else None))
        for month in range(1, 7)
    ]
    assert _history_needs_fallback(low_units)

    healthy_history = [
        HistoryEntry(month=f"2026-{month:02d}", units=100)
        for month in range(1, 5)
    ]
    assert not _history_needs_fallback(healthy_history)
