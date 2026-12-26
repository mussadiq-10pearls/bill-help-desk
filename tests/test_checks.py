import sys
from pathlib import Path

import pytest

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


@pytest.mark.skip(reason="Temporarily skipped")
def test_usage_history_comparison_is_computed_in_python():
    from core.qa import answer_question

    payload = {
        "level1": {
            "provider": "IESCO",
            "bill_month": "2026-09",
            "units_consumed": 177,
        },
        "usage_history": {
            "2026-07": 243,
        },
    }

    answer = answer_question(
        payload, "How does my usage this month compare with July 2026?"
    )

    assert "66 units lower" in answer
    assert "-27.16%" in answer


@pytest.mark.skip(reason="Temporarily skipped")
def test_ke_july_usage_history_and_comparison():
    from core.extractor import extract_bill
    from core.qa import answer_question
    from pathlib import Path

    wrapper = extract_bill(Path("test/bills/KESC_0005.png"))
    answer = answer_question(
        wrapper,
        "How does my usage this month compare with July 2025?",
    )

    assert wrapper.usage_history["2025-07"] == 306
    assert "286 units" in answer
    assert "July 2025's 306 units" in answer
    assert "20 units lower" in answer


def test_linear_trend_requires_two_usable_history_points():
    from core.qa import answer_question

    payload = {
        "level1": {"bill_month": "2026-09"},
        "usage_history": {"2026-08": None},
    }

    answer = answer_question(
        payload,
        "Based on the 12 months trend, how many units should I expect next month?",
    )

    assert answer == "Insufficient usage history to estimate next month's consumption."


def test_linear_trend_shows_negative_regression_and_floors_result():
    from core.qa import answer_question

    payload = {
        "usage_history": {
            "2026-01": 100,
            "2026-02": 50,
            "2026-03": 0,
        },
    }

    answer = answer_question(
        payload,
        "Based on the 12 months trend, how many units should I expect next month?",
    )

    assert "raw mathematical next-month estimate -50 units" in answer
    assert "slope -50 units/month" in answer
    assert "next-month estimate is 0 units" in answer
    assert "floored at 0 units" in answer
