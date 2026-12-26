import json
import sys
from pathlib import Path

import pytest


SOURCE_DIR = Path(__file__).resolve().parents[1] / "source"
if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from core.csv_io import read_csv, write_level1_csv, write_level2_csv


def test_level1_template_row_order_is_preserved(tmp_path):
    template = tmp_path / "level1-template.csv"
    output = tmp_path / "level1.csv"
    template.write_text(
        "bill_id,json\nSECOND,\nFIRST,\nTHIRD,\n",
        encoding="utf-8",
    )
    results = [
        {"level1": {"provider": "Second"}},
        {"level1": {"provider": "First"}},
        {"level1": {"provider": "Third"}},
    ]

    write_level1_csv(template, output, results)

    _, rows = read_csv(output)
    assert [row["bill_id"] for row in rows] == ["SECOND", "FIRST", "THIRD"]


def test_level2_template_row_order_is_preserved(tmp_path):
    template = tmp_path / "level2-template.csv"
    output = tmp_path / "level2.csv"
    template.write_text(
        "bill_id,question_id,question,answer\n"
        "B2,Q1,Second first?,\n"
        "B1,Q1,First second?,\n",
        encoding="utf-8",
    )

    write_level2_csv(
        template,
        output,
        {
            "B2": {"Q1": "Answer two"},
            "B1": {"Q1": "Answer one"},
        },
    )

    _, rows = read_csv(output)
    assert [(row["bill_id"], row["answer"]) for row in rows] == [
        ("B2", "Answer two"),
        ("B1", "Answer one"),
    ]


def test_level1_output_is_valid_single_line_json_utf8(tmp_path):
    template = tmp_path / "level1-template.csv"
    output = tmp_path / "level1.csv"
    template.write_text("bill_id,json\nUNICODE,\n", encoding="utf-8")

    write_level1_csv(
        template,
        output,
        [{"level1": {"provider": "Café", "note": "naïve\nvalue"}}],
    )

    raw = output.read_bytes()
    assert b"Caf\xc3\xa9" in raw
    _, rows = read_csv(output)
    json_text = rows[0]["json"]
    assert "\r" not in json_text
    assert "\n" not in json_text
    assert json.loads(json_text) == {
        "provider": "Café",
        "note": "naïve\nvalue",
    }
    raw.decode("utf-8", errors="strict")


def test_read_csv_rejects_invalid_utf8(tmp_path):
    invalid_csv = tmp_path / "invalid.csv"
    invalid_csv.write_bytes(b"bill_id,json\nB1,\xff\n")

    with pytest.raises(UnicodeDecodeError):
        read_csv(invalid_csv)
