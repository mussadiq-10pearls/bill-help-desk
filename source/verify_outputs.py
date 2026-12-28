"""Automated cross-check for Level 1 & Level 2 outputs (zero API calls)."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
LEVEL1_CSV = PROJECT / "output" / "level1.csv"
LEVEL2_CSV = PROJECT / "output" / "level2.csv"
BILLS_DIR = PROJECT / "test" / "bills"
CACHE_DIR = PROJECT / "source" / ".cache"

EXPECTED_QIDS = {f"Q{i}" for i in range(1, 13)}
ERROR_MARKERS = ("api failed", "llm fallback", "traceback", "nan")


def extract_numbers(text: str) -> list[float]:
    return [
        float(m.replace(",", "")) for m in re.findall(r"-?\d[\d,]*(?:\.\d+)?", text)
    ]


def num_in_text(target: float, text: str, tol: float = 0.05) -> bool:
    return any(abs(n - target) <= tol for n in extract_numbers(text))


def find_bill_image(bill_id: str) -> Path | None:
    for p in BILLS_DIR.iterdir():
        if p.is_file() and p.stem == bill_id:
            return p
    return None


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_history_map(cached: dict[str, Any]) -> dict[str, float]:
    """Normalize cached history into a sorted {YYYY-MM: units} dict."""
    result: dict[str, float] = {}
    usage_history = cached.get("usage_history")
    if isinstance(usage_history, dict):
        for month, units in usage_history.items():
            val = _num(units)
            if (
                isinstance(month, str)
                and re.fullmatch(r"20\d{2}-\d{2}", month.strip())
                and val is not None
                and val >= 0
            ):
                result[month.strip()] = val
    if result:
        return dict(sorted(result.items()))

    raw_history = cached.get("history")
    if isinstance(raw_history, list):
        for entry in raw_history:
            if not isinstance(entry, dict):
                continue
            month = entry.get("month")
            units = _num(entry.get("units"))
            if (
                isinstance(month, str)
                and re.fullmatch(r"20\d{2}-\d{2}", month.strip())
                and units is not None
                and units >= 0
            ):
                result[month.strip()] = units
    return dict(sorted(result.items()))


def linear_forecast(items: list[tuple[str, float]]) -> tuple[float, float] | None:
    if len(items) < 2:
        return None
    n = len(items)
    xs = list(range(n))
    ys = [units for _, units in items]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom
    forecast = mean_y + slope * (n - mean_x)
    return forecast, slope


def check_history_questions(
    bill_id: str,
    l1: dict[str, Any],
    cached: dict[str, Any],
    q_answers: dict[str, str],
    errors: list[str],
) -> None:
    """Recompute Q5–Q12 from cached history and compare against output/level2.csv."""
    history = load_history_map(cached)
    rich_history = (
        cached.get("history") if isinstance(cached.get("history"), list) else []
    )
    ordered = sorted(history.items())
    current_units = _num(l1.get("units_consumed"))
    current_bill = _num(l1.get("current_bill"))

    # --- Q5: Same month last year ---
    q5 = q_answers.get("Q5", "")
    bill_month = l1.get("bill_month")
    if isinstance(bill_month, str) and re.fullmatch(r"20\d{2}-\d{2}", bill_month):
        year, month_num = (int(p) for p in bill_month.split("-"))
        ly_key = f"{year - 1:04d}-{month_num:02d}"
        prev = history.get(ly_key)
        if prev is None:
            if "not available" not in q5.lower():
                errors.append(
                    f"{bill_id} [Q5]: Expected 'not available' for missing {ly_key}, got: {q5}"
                )
        elif current_units is not None:
            diff = abs(current_units - prev)
            if not (num_in_text(prev, q5) and num_in_text(diff, q5)):
                errors.append(
                    f"{bill_id} [Q5]: Expected prev={prev}, diff={round(diff, 2)} -> got: {q5}"
                )

    # --- Q6: Average monthly units ---
    q6 = q_answers.get("Q6", "")
    if history:
        avg = round(sum(history.values()) / len(history), 2)
        if not num_in_text(avg, q6):
            errors.append(f"{bill_id} [Q6]: Expected avg={avg} -> got: {q6}")
        if current_units is not None:
            diff = abs(current_units - avg)
            if not num_in_text(diff, q6):
                errors.append(
                    f"{bill_id} [Q6]: Expected diff={round(diff, 2)} -> got: {q6}"
                )
    elif "not available" not in q6.lower():
        errors.append(
            f"{bill_id} [Q6]: No history, expected 'not available' -> got: {q6}"
        )

    # --- Q7: Summer (Jun-Aug) vs Winter (Dec-Feb) ---
    q7 = q_answers.get("Q7", "")
    summer_items = [(m, u) for m, u in history.items() if int(m[-2:]) in (6, 7, 8)]
    winter_items = [(m, u) for m, u in history.items() if int(m[-2:]) in (12, 1, 2)]
    has_summer = {6, 7, 8}.issubset({int(m[-2:]) for m, _ in summer_items})
    has_winter = {12, 1, 2}.issubset({int(m[-2:]) for m, _ in winter_items})
    if has_summer and has_winter:
        s_sum = sum(u for _, u in summer_items)
        w_sum = sum(u for _, u in winter_items)
        diff = abs(s_sum - w_sum)
        if not (
            num_in_text(s_sum, q7) and num_in_text(w_sum, q7) and num_in_text(diff, q7)
        ):
            errors.append(
                f"{bill_id} [Q7]: Expected summer={s_sum}, winter={w_sum}, diff={diff} -> got: {q7}"
            )
    elif "not available" not in q7.lower():
        errors.append(
            f"{bill_id} [Q7]: Incomplete season months, expected 'not available' -> got: {q7}"
        )

    # --- Q8: Payment status ---
    q8 = q_answers.get("Q8", "")
    known = [
        e
        for e in rich_history
        if isinstance(e, dict) and e.get("payment") not in (None, "", "unknown")
    ]
    unpaid = [
        e
        for e in known
        if str(e.get("payment")).lower() in ("unpaid", "overdue", "due")
    ]
    if not rich_history or not known:
        if "not printed" not in q8.lower() and "not available" not in q8.lower():
            errors.append(
                f"{bill_id} [Q8]: No printed payments, expected unavailable -> got: {q8}"
            )
    elif unpaid:
        if "unpaid" not in q8.lower() and "overdue" not in q8.lower():
            errors.append(
                f"{bill_id} [Q8]: Expected unpaid/overdue notice -> got: {q8}"
            )
    elif not num_in_text(len(known), q8):
        errors.append(
            f"{bill_id} [Q8]: Expected count={len(known)} payment entries -> got: {q8}"
        )

    # --- Q9: Last 3 months trend ---
    q9 = q_answers.get("Q9", "")
    recent = ordered[-3:] if len(ordered) >= 3 else ordered
    if len(recent) >= 2:
        delta = recent[-1][1] - recent[0][1]
        if not num_in_text(delta, q9):
            errors.append(
                f"{bill_id} [Q9]: Expected 3-month delta={delta} -> got: {q9}"
            )
    elif "not available" not in q9.lower():
        errors.append(
            f"{bill_id} [Q9]: Insufficient history, expected 'not available' -> got: {q9}"
        )

    # --- Q10: Next-month linear forecast ---
    q10 = q_answers.get("Q10", "")
    window = ordered[-12:] if len(ordered) >= 12 else ordered
    fc = linear_forecast(window)
    if fc is not None:
        raw_forecast, slope = fc
        floored = max(0.0, round(raw_forecast, 2))
        if not (
            num_in_text(floored, q10) and num_in_text(round(slope, 2), q10, tol=0.1)
        ):
            errors.append(
                f"{bill_id} [Q10]: Expected forecast={floored}, slope={round(slope, 2)} -> got: {q10}"
            )
    elif "insufficient" not in q10.lower():
        errors.append(
            f"{bill_id} [Q10]: Insufficient history, expected notice -> got: {q10}"
        )

    # --- Q11: Monthly budget from bill_amount history ---
    q11 = q_answers.get("Q11", "")
    amounts = [
        _num(e.get("bill_amount"))
        for e in rich_history
        if isinstance(e, dict) and _num(e.get("bill_amount")) is not None
    ]
    if amounts:
        avg_budget = round(sum(amounts) / len(amounts), 2)
        annual = round(avg_budget * 12, 2)
        if not (num_in_text(avg_budget, q11) and num_in_text(annual, q11)):
            errors.append(
                f"{bill_id} [Q11]: Expected monthly={avg_budget}, annual={annual} -> got: {q11}"
            )
    elif "not available" not in q11.lower():
        errors.append(
            f"{bill_id} [Q11]: No bill_amount history, expected 'not available' -> got: {q11}"
        )

    # --- Q12: Rough bill estimate at last month's units ---
    q12 = q_answers.get("Q12", "")
    if ordered and current_units and current_bill is not None:
        last_units = ordered[-1][1]
        estimate = round(last_units * (current_bill / current_units), 2)
        if not (num_in_text(last_units, q12) and num_in_text(estimate, q12)):
            errors.append(
                f"{bill_id} [Q12]: Expected last_units={last_units}, estimate={estimate} -> got: {q12}"
            )
    elif "not available" not in q12.lower():
        errors.append(
            f"{bill_id} [Q12]: Missing inputs, expected 'not available' -> got: {q12}"
        )


def main() -> int:
    if not LEVEL1_CSV.exists() or not LEVEL2_CSV.exists():
        print("FAIL: Missing output/level1.csv or output/level2.csv")
        return 1

    l1_map: dict[str, dict[str, Any]] = {}
    with LEVEL1_CSV.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            l1_map[row["bill_id"]] = json.loads(row["json"])

    l2_map: dict[str, dict[str, str]] = {}
    with LEVEL2_CSV.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            l2_map.setdefault(row["bill_id"], {})[row["question_id"]] = (
                row["answer"] or ""
            )

    errors: list[str] = []
    warnings: list[str] = []
    cache_checked = 0

    for bill_id, d in sorted(l1_map.items()):
        # --- 1. Level 1 internal math ---
        charges = d.get("charges") or []
        taxes = d.get("taxes") or []
        c_sum = round(sum(float(c.get("amount", 0)) for c in charges), 2)
        t_sum = round(sum(float(t.get("amount", 0)) for t in taxes), 2)

        if (
            d.get("total_charges") is not None
            and abs(c_sum - float(d["total_charges"])) > 0.05
        ):
            errors.append(
                f"{bill_id} [L1]: sum(charges)={c_sum} != total_charges={d['total_charges']}"
            )
        if (
            d.get("total_taxes") is not None
            and abs(t_sum - float(d["total_taxes"])) > 0.05
        ):
            errors.append(
                f"{bill_id} [L1]: sum(taxes)={t_sum} != total_taxes={d['total_taxes']}"
            )

        # --- 2. Completeness (all 12 questions) ---
        q_answers = l2_map.get(bill_id, {})
        missing_q = sorted(EXPECTED_QIDS - set(q_answers.keys()))
        if missing_q:
            errors.append(f"{bill_id} [L2]: Missing questions {missing_q}")

        for qid in sorted(EXPECTED_QIDS):
            ans = q_answers.get(qid, "").strip()
            if not ans:
                errors.append(f"{bill_id} [{qid}]: Empty answer")
                continue
            lower = ans.lower()
            if any(marker in lower for marker in ERROR_MARKERS):
                errors.append(f"{bill_id} [{qid}]: Error marker found -> {ans[:80]}")

        # --- 3. Q2 (Highest month) sanity check ---
        q2 = q_answers.get("Q2", "")
        nums_q2 = [n for n in extract_numbers(q2) if n not in (2025, 2026)]
        if nums_q2:
            peak_units = nums_q2[-1]
            curr_units = d.get("units_consumed") or 0
            if peak_units > 2500 or (curr_units and peak_units > curr_units * 8):
                warnings.append(
                    f"{bill_id} [Q2]: Suspicious peak={peak_units} units (current={curr_units}) -> check image!"
                )

        # --- 4. Q3 (FPA/FCA) cross-check against Level 1 ---
        q3 = q_answers.get("Q3", "")
        fpa_vals = [
            float(c["amount"])
            for c in charges
            if str(c.get("type", "")).strip().lower() == "fpa"
        ]
        if fpa_vals:
            fpa_total = round(sum(fpa_vals), 2)
            if "not printed" in q3.lower() or not num_in_text(fpa_total, q3):
                errors.append(
                    f"{bill_id} [Q3]: L1 has FPA={fpa_total} but Q3 says: {q3}"
                )

        # --- 5. Q4 (Late Payment Surcharge) cross-check ---
        q4 = q_answers.get("Q4", "")
        within = d.get("payable_within_due_date")
        after = d.get("payable_after_due_date")
        if within is not None and after is not None:
            diff = round(float(after) - float(within), 2)
            if not (
                num_in_text(within, q4)
                and num_in_text(after, q4)
                and num_in_text(diff, q4)
            ):
                errors.append(
                    f"{bill_id} [Q4]: Expected within={within}, after={after}, diff={diff} -> Q4 says: {q4}"
                )

        # --- 6. Cache sync + Q5–Q12 exact recomputation ---
        img_path = find_bill_image(bill_id)
        if img_path and CACHE_DIR.exists():
            cf = CACHE_DIR / f"{hashlib.sha256(img_path.read_bytes()).hexdigest()}.json"
            if cf.exists():
                cache_checked += 1
                cached = json.loads(cf.read_text(encoding="utf-8"))
                cl1 = cached.get("level1", {})
                cc_sum = round(
                    sum(float(c.get("amount", 0)) for c in cl1.get("charges", [])), 2
                )
                ct_sum = round(
                    sum(float(t.get("amount", 0)) for t in cl1.get("taxes", [])), 2
                )
                if (
                    d.get("total_charges") is not None
                    and abs(cc_sum - float(d["total_charges"])) > 0.05
                ):
                    errors.append(
                        f"{bill_id} [CACHE]: cached charges={cc_sum} != L1 total_charges={d['total_charges']}"
                    )
                if (
                    d.get("total_taxes") is not None
                    and abs(ct_sum - float(d["total_taxes"])) > 0.05
                ):
                    errors.append(
                        f"{bill_id} [CACHE]: cached taxes={ct_sum} != L1 total_taxes={d['total_taxes']}"
                    )
                if after is not None and cl1.get("payable_after_due_date") != after:
                    errors.append(
                        f"{bill_id} [CACHE]: cached after_due={cl1.get('payable_after_due_date')} != L1={after}"
                    )

                check_history_questions(bill_id, d, cached, q_answers, errors)

    print(
        f"Checked {len(l1_map)} bills ({sum(len(v) for v in l2_map.values())} L2 answers). "
        f"Q5-Q12 cache checks run on {cache_checked}/{len(l1_map)} bills."
    )
    print(f"Errors: {len(errors)} | Warnings: {len(warnings)}")

    for w in warnings:
        print(f"  WARN: {w}")
    for e in errors:
        print(f"  FAIL: {e}")

    if not errors:
        print("ALL AUTOMATED CHECKS PASSED.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
