import sys
from pathlib import Path


SOURCE_DIR = Path(__file__).resolve().parents[1] / "source"
if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from core.checks import bill_check


def _level1(**overrides):
    payload = {
        "previous_reading": 100,
        "current_reading": 150,
        "units_consumed": 50,
        "charges": [{"amount": 1000}, {"amount": 250}],
        "total_charges": 1250,
        "taxes": [{"amount": 100}],
        "total_taxes": 100,
        "current_bill": 1350,
        "due_date": "2026-01-15",
        "payable_within_due_date": 1350,
    }
    payload.update(overrides)
    return {"level1": payload}


def test_exact_match_passes():
    result = bill_check(_level1())

    assert result["units"]["status"] == "Match"
    assert result["charges"]["status"] == "Match"
    assert result["taxes"]["status"] == "Match"
    assert result["current_bill"]["status"] == "Match"
    assert result["case_status"] == "Ready"


def test_difference_within_one_pkr_unit_tolerance_passes():
    result = bill_check(_level1(total_charges=1251, current_bill=1351))

    assert result["charges"]["status"] == "Match"
    assert result["current_bill"]["status"] == "Match"
    assert result["charges"]["tolerance"] == 1.0


def test_difference_exceeding_tolerance_flags_mismatch():
    result = bill_check(_level1(total_charges=1252))

    assert result["charges"]["status"] == "Doesn't match"
    assert result["charges"]["calculated"] == 1250
    assert result["charges"]["compared"] == 1252
    assert result["case_status"] == "Needs review"


def test_missing_or_none_printed_value_is_handled_gracefully():
    result = bill_check(_level1(units_consumed=None, total_charges=None))

    assert result["units"]["status"] == "Can't check"
    assert result["units"]["compared"] is None
    assert result["charges"]["status"] == "Can't check"
    assert result["charges"]["compared"] is None
    assert "No printable charge total" in result["charges"]["reason"]
