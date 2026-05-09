import csv
from collections import defaultdict
from pathlib import Path
from typing import Dict, List


FILLABILITY_LOG_PATH = Path("logs/fillability_checks.csv")


def main() -> None:
    if not FILLABILITY_LOG_PATH.exists():
        print(f"Missing file: {FILLABILITY_LOG_PATH}")
        return

    with FILLABILITY_LOG_PATH.open("r", newline="") as csv_file:
        rows = list(csv.DictReader(csv_file))

    if not rows:
        print("No fillability checks yet.")
        return

    print("Fillability report")
    print("=" * 72)
    print_summary("all checks", rows)
    print_group_report("by delay", rows, lambda row: f"{row.get('delay_seconds', '')}s")
    print_group_report("by side", rows, lambda row: row.get("alert_side", ""))


def print_group_report(title: str, rows: List[Dict[str, str]], key_func) -> None:
    print(title)
    grouped = defaultdict(list)
    for row in rows:
        grouped[key_func(row)].append(row)

    for key in sorted(grouped):
        print_summary(f"  {key}", grouped[key])


def print_summary(label: str, rows: List[Dict[str, str]]) -> None:
    actionable_rows = [row for row in rows if is_true(row.get("best_ask_still_actionable", ""))]
    error_rows = [row for row in rows if row.get("check_error")]
    slippages = [
        to_float(row, "checked_best_ask") - to_float(row, "alert_market_price")
        for row in rows
        if row.get("checked_best_ask") and row.get("alert_market_price")
    ]
    best_ask_evs = [
        to_float(row, "best_ask_ev")
        for row in rows
        if row.get("best_ask_ev")
    ]

    print(
        f"{label}: n={len(rows)} "
        f"actionable={len(actionable_rows)} "
        f"actionable_rate={percent(len(actionable_rows) / len(rows))} "
        f"errors={len(error_rows)} "
        f"avg_slippage={average(slippages):+.3f} "
        f"avg_best_ask_ev={average(best_ask_evs):.3f}"
    )


def is_true(value: str) -> bool:
    return str(value).strip().lower() == "true"


def to_float(row: Dict[str, str], key: str) -> float:
    try:
        return float(row.get(key) or 0)
    except ValueError:
        return 0.0


def average(values: List[float]) -> float:
    if not values:
        return 0.0

    return sum(values) / len(values)


def percent(value: float) -> str:
    return f"{value:.1%}"


if __name__ == "__main__":
    main()
