import csv
import json
import os
import shutil
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests
from dotenv import load_dotenv


LOG_SOURCES = [
    ("official", "Official alerts", "logs/alerts.csv"),
    ("shadow", "Shadow alerts", "logs/shadow_alerts.csv"),
    ("candidate", "Candidate alerts", "logs/candidate_alerts.csv"),
]
LOG_FILES = [file_path for _, _, file_path in LOG_SOURCES]

SETTLEMENT_DELAY_SECONDS = 120
STRATEGY_VERSION_COLUMN = "strategy_version"
FINAL_OUTCOME_COLUMN = "final_outcome"
RESULT_COLUMN = "result"
SIGNAL_TIER_COLUMN = "signal_tier"
INITIAL_BANKROLL_DOLLARS = 100.0
FIXED_STAKE_DOLLARS = 5.0


def main() -> None:
    load_dotenv()
    gamma_api_base = os.getenv("GAMMA_API_BASE", "https://gamma-api.polymarket.com").rstrip("/")

    outcome_cache: Dict[str, Optional[str]] = {}

    for file_path in LOG_FILES:
        path = Path(file_path)
        if not path.exists():
            print(f"Skipped missing file: {file_path}")
            continue

        updated_count = update_log_file(path, gamma_api_base, outcome_cache)
        print(f"{file_path}: updated {updated_count} row(s)")

    print_analysis_report()


def update_log_file(
    path: Path,
    gamma_api_base: str,
    outcome_cache: Dict[str, Optional[str]],
) -> int:
    rows, fieldnames = read_csv(path)
    if not rows:
        return 0

    fieldnames = ensure_fieldnames(fieldnames)
    updated_count = 0

    for row in rows:
        slug = row.get("market_slug", "")
        alert_side = row.get("alert_side", "").upper()
        if not slug or not alert_side:
            continue

        if not is_ready_for_result_lookup(slug):
            continue

        if slug not in outcome_cache:
            try:
                outcome_cache[slug] = fetch_final_outcome(gamma_api_base, slug)
            except requests.RequestException as error:
                print(f"Result lookup failed for {slug}: {error}")
                outcome_cache[slug] = None

        final_outcome = outcome_cache[slug]
        if final_outcome is None:
            continue

        changed = False

        if not row.get(FINAL_OUTCOME_COLUMN):
            row[FINAL_OUTCOME_COLUMN] = final_outcome
            changed = True

        if not row.get(RESULT_COLUMN):
            row[RESULT_COLUMN] = "win" if alert_side == final_outcome else "loss"
            changed = True

        if changed:
            updated_count += 1

    if updated_count:
        backup_csv(path)
        write_csv(path, fieldnames, rows)

    return updated_count


def read_csv(path: Path) -> tuple:
    with path.open("r", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        rows = list(reader)
        fieldnames = reader.fieldnames or []

    return rows, fieldnames


def write_csv(path: Path, fieldnames: List[str], rows: List[Dict[str, str]]) -> None:
    with path.open("w", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def ensure_fieldnames(fieldnames: List[str]) -> List[str]:
    updated = list(fieldnames)

    if STRATEGY_VERSION_COLUMN not in updated:
        insert_index = 1 if updated and updated[0] == "timestamp" else len(updated)
        updated.insert(insert_index, STRATEGY_VERSION_COLUMN)

    if FINAL_OUTCOME_COLUMN not in updated:
        result_index = updated.index(RESULT_COLUMN) if RESULT_COLUMN in updated else len(updated)
        updated.insert(result_index, FINAL_OUTCOME_COLUMN)

    if RESULT_COLUMN not in updated:
        updated.append(RESULT_COLUMN)

    return updated


def backup_csv(path: Path) -> None:
    backup_path = path.with_name(
        f"{path.stem}_before_analyze_{datetime.now().strftime('%Y%m%d_%H%M%S')}{path.suffix}"
    )
    shutil.copy2(path, backup_path)


def is_ready_for_result_lookup(slug: str) -> bool:
    start_timestamp = extract_start_timestamp(slug)
    if start_timestamp is None:
        return False

    market_end_timestamp = start_timestamp + 300
    return time.time() >= market_end_timestamp + SETTLEMENT_DELAY_SECONDS


def extract_start_timestamp(slug: str) -> Optional[int]:
    try:
        return int(slug.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return None


def fetch_final_outcome(gamma_api_base: str, slug: str) -> Optional[str]:
    response = requests.get(
        f"{gamma_api_base}/events",
        params={"slug": slug, "closed": "true"},
        timeout=15,
    )
    response.raise_for_status()

    events = response.json()
    if not events:
        return None

    markets = events[0].get("markets") or []
    if not markets:
        return None

    market = markets[0]
    if not market.get("closed"):
        return None

    outcomes = parse_json_field(market.get("outcomes"))
    outcome_prices = parse_json_field(market.get("outcomePrices"))

    if not outcomes or not outcome_prices or len(outcomes) != len(outcome_prices):
        return None

    prices = [float(price) for price in outcome_prices]
    winner_index = max(range(len(prices)), key=lambda index: prices[index])

    if prices[winner_index] < 0.9:
        return None

    return normalize_outcome(outcomes[winner_index])


def parse_json_field(value):
    if isinstance(value, list):
        return value

    if isinstance(value, str):
        return json.loads(value)

    return []


def normalize_outcome(outcome) -> str:
    normalized = str(outcome).strip().lower()

    if normalized in ["up", "yes"]:
        return "YES"

    if normalized in ["down", "no"]:
        return "NO"

    return normalized.upper()


def print_analysis_report() -> None:
    print("\nAnalysis report")
    print("=" * 72)

    all_rows = []
    for tier, label, file_path in LOG_SOURCES:
        path = Path(file_path)
        if not path.exists():
            continue

        rows, _ = read_csv(path)
        rows = add_report_metadata(rows, tier)
        all_rows.extend(rows)
        print_strategy_report(label, rows)

    print_unified_report(all_rows)


def add_report_metadata(rows: List[Dict[str, str]], tier: str) -> List[Dict[str, str]]:
    updated_rows = []
    for row in rows:
        updated = dict(row)
        updated[SIGNAL_TIER_COLUMN] = tier
        if not updated.get(STRATEGY_VERSION_COLUMN):
            updated[STRATEGY_VERSION_COLUMN] = "unknown"
        updated_rows.append(updated)

    return updated_rows


def print_unified_report(rows: List[Dict[str, str]]) -> None:
    if not rows:
        return

    settled_rows = [row for row in rows if normalized_result(row)]
    open_rows = [row for row in rows if not normalized_result(row)]

    print("\nUnified strategy review")
    print("=" * 72)
    print(f"rows={len(rows)} settled={len(settled_rows)} open={len(open_rows)}")

    if not settled_rows:
        return

    market_level_rows = first_signal_per_market(settled_rows)
    print_summary("all tiers event-level", settled_rows)
    print_summary("all tiers market-level first signal", market_level_rows)
    print_conflict_summary(rows)

    print_group_report("by tier", settled_rows, lambda row: row.get(SIGNAL_TIER_COLUMN, "unknown"))
    print_group_report("by strategy version", settled_rows, strategy_version)
    print_group_report("by side", settled_rows, lambda row: row.get("alert_side", ""))
    print_group_report("by market price", settled_rows, lambda row: bucket_market_price(to_float(row, "market_price")))
    print_group_report("by estimated EV", settled_rows, lambda row: bucket_estimated_ev(to_float(row, "estimated_ev")))
    print_group_report(
        "by seconds after market start",
        settled_rows,
        lambda row: bucket_seconds_after_start(to_float(row, "seconds_after_market_start")),
    )
    print_group_report(
        "by missed official rules",
        [row for row in settled_rows if row.get("missed_official_rules")],
        lambda row: row.get("missed_official_rules", ""),
    )
    print_simulation_report(settled_rows)


def print_strategy_report(label: str, rows: List[Dict[str, str]]) -> None:
    settled_rows = [row for row in rows if normalized_result(row)]
    open_rows = [row for row in rows if not normalized_result(row)]

    print(f"\n{label}")
    print("-" * 72)
    print(f"rows={len(rows)} settled={len(settled_rows)} open={len(open_rows)}")

    if not settled_rows:
        return

    print_summary("event-level", settled_rows)
    print_market_level_summary(settled_rows)
    print_conflict_summary(rows)

    print_group_report("by side", settled_rows, lambda row: row.get("alert_side", ""))
    print_group_report("by strategy version", settled_rows, strategy_version)
    print_group_report("by market price", settled_rows, lambda row: bucket_market_price(to_float(row, "market_price")))
    print_group_report("by estimated EV", settled_rows, lambda row: bucket_estimated_ev(to_float(row, "estimated_ev")))
    print_group_report(
        "by seconds after market start",
        settled_rows,
        lambda row: bucket_seconds_after_start(to_float(row, "seconds_after_market_start")),
    )
    print_simulation_report(settled_rows)


def print_summary(label: str, rows: List[Dict[str, str]]) -> None:
    wins = [row for row in rows if normalized_result(row) == "win"]
    pnls = [unit_pnl(row) for row in rows]
    avg_price = average_float(rows, "market_price")
    win_rate = len(wins) / len(rows)
    cost = total_contract_cost(rows)

    print(
        f"{label}: n={len(rows)} wins={len(wins)} losses={len(rows) - len(wins)} "
        f"win_rate={percent(win_rate)} "
        f"avg_price={avg_price:.3f} "
        f"realized_edge={percent(win_rate - avg_price)} "
        f"avg_model={average_float(rows, 'model_probability'):.3f} "
        f"avg_ev={average_float(rows, 'estimated_ev'):.3f} "
        f"total_pnl={sum(pnls):.3f} avg_pnl={average(pnls):.3f} "
        f"cost_roi={percent(sum(pnls) / cost if cost else 0)} "
        f"profit_factor={format_ratio(profit_factor(pnls))}"
    )


def print_market_level_summary(rows: List[Dict[str, str]]) -> None:
    print_summary("market-level first signal", first_signal_per_market(rows))


def print_conflict_summary(rows: List[Dict[str, str]]) -> None:
    duplicate_markets = 0
    conflicts = []

    for market_slug, market_rows in group_by(rows, lambda row: row.get("market_slug", "")).items():
        if len(market_rows) > 1:
            duplicate_markets += 1

        sides = {row.get("alert_side", "") for row in market_rows}
        if len(sides) > 1:
            conflicts.append((market_slug, sorted(sides), len(market_rows)))

    print(f"duplicate_markets={duplicate_markets} conflict_markets={len(conflicts)}")
    for market_slug, sides, count in conflicts[:8]:
        print(f"  conflict {market_slug}: sides={','.join(sides)} rows={count}")


def print_group_report(
    title: str,
    rows: List[Dict[str, str]],
    group_func: Callable[[Dict[str, str]], str],
) -> None:
    print(title)
    grouped_rows = group_by(rows, group_func)

    for group_name in sorted(grouped_rows):
        group_rows = grouped_rows[group_name]
        wins = sum(1 for row in group_rows if normalized_result(row) == "win")
        pnls = [unit_pnl(row) for row in group_rows]
        print(
            f"  {group_name}: n={len(group_rows)} win_rate={percent(wins / len(group_rows))} "
            f"avg_price={average_float(group_rows, 'market_price'):.3f} "
            f"total_pnl={sum(pnls):.3f} avg_pnl={average(pnls):.3f}"
        )


def print_simulation_report(rows: List[Dict[str, str]]) -> None:
    print("strategy simulations (market-level first signal)")

    scenarios = [
        ("baseline", lambda row: True),
        ("exclude price <30%", lambda row: to_float(row, "market_price") >= 0.30),
        ("price 30-50%", lambda row: 0.30 <= to_float(row, "market_price") < 0.50),
        ("price 30-45%", lambda row: 0.30 <= to_float(row, "market_price") < 0.45),
        ("price 30-40%", lambda row: 0.30 <= to_float(row, "market_price") < 0.40),
        (
            "start 60-180s",
            lambda row: 60 <= to_float(row, "seconds_after_market_start") < 180,
        ),
        (
            "price 30-50% + start 60-180s",
            lambda row: (
                0.30 <= to_float(row, "market_price") < 0.50
                and 60 <= to_float(row, "seconds_after_market_start") < 180
            ),
        ),
        (
            "price 30-45% + start 60-180s",
            lambda row: (
                0.30 <= to_float(row, "market_price") < 0.45
                and 60 <= to_float(row, "seconds_after_market_start") < 180
            ),
        ),
        (
            "EV >=15% + price 30-50%",
            lambda row: (
                to_float(row, "estimated_ev") >= 0.15
                and 0.30 <= to_float(row, "market_price") < 0.50
            ),
        ),
    ]

    for scenario_name, predicate in scenarios:
        scenario_rows = first_signal_per_market([row for row in rows if predicate(row)])
        print_backtest_line(scenario_name, scenario_rows)


def print_backtest_line(label: str, rows: List[Dict[str, str]]) -> None:
    if not rows:
        print(f"  {label}: n=0")
        return

    wins = [row for row in rows if normalized_result(row) == "win"]
    pnls = [unit_pnl(row) for row in rows]
    win_rate = len(wins) / len(rows)
    avg_price = average_float(rows, "market_price")
    cost = total_contract_cost(rows)
    fixed_profit = sum(fixed_stake_pnl(row) for row in rows)

    print(
        f"  {label}: n={len(rows)} "
        f"win_rate={percent(win_rate)} "
        f"avg_price={avg_price:.3f} "
        f"realized_edge={percent(win_rate - avg_price)} "
        f"total_pnl={sum(pnls):.3f} "
        f"avg_pnl={average(pnls):.3f} "
        f"cost_roi={percent(sum(pnls) / cost if cost else 0)} "
        f"profit_factor={format_ratio(profit_factor(pnls))} "
        f"max_drawdown={max_drawdown(rows):.3f} "
        f"${FIXED_STAKE_DOLLARS:.0f}_stake_profit={fixed_profit:.2f} "
        f"${FIXED_STAKE_DOLLARS:.0f}_stake_final={INITIAL_BANKROLL_DOLLARS + fixed_profit:.2f}"
    )


def first_signal_per_market(rows: List[Dict[str, str]]) -> List[Dict[str, str]]:
    first_rows = []
    for _, market_rows in group_by(rows, lambda row: row.get("market_slug", "")).items():
        first_rows.append(sorted(market_rows, key=lambda row: row.get("timestamp", ""))[0])

    return sorted(first_rows, key=lambda row: row.get("timestamp", ""))


def group_by(
    rows: List[Dict[str, str]],
    group_func: Callable[[Dict[str, str]], str],
) -> Dict[str, List[Dict[str, str]]]:
    grouped_rows: Dict[str, List[Dict[str, str]]] = defaultdict(list)

    for row in rows:
        grouped_rows[group_func(row)].append(row)

    return grouped_rows


def normalized_result(row: Dict[str, str]) -> str:
    value = (row.get(RESULT_COLUMN) or "").strip().lower()

    if value in ["win", "won"]:
        return "win"

    if value in ["loss", "lost", "lose"]:
        return "loss"

    return ""


def strategy_version(row: Dict[str, str]) -> str:
    return row.get(STRATEGY_VERSION_COLUMN) or "unknown"


def unit_pnl(row: Dict[str, str]) -> float:
    market_price = to_float(row, "market_price")

    if normalized_result(row) == "win":
        return 1 - market_price

    if normalized_result(row) == "loss":
        return -market_price

    return 0.0


def fixed_stake_pnl(row: Dict[str, str]) -> float:
    market_price = to_float(row, "market_price")
    if market_price <= 0:
        return 0.0

    if normalized_result(row) == "win":
        return FIXED_STAKE_DOLLARS * ((1 / market_price) - 1)

    if normalized_result(row) == "loss":
        return -FIXED_STAKE_DOLLARS

    return 0.0


def to_float(row: Dict[str, str], key: str) -> float:
    try:
        return float(row.get(key) or 0)
    except ValueError:
        return 0.0


def average_float(rows: List[Dict[str, str]], key: str) -> float:
    return average([to_float(row, key) for row in rows])


def average(values: List[float]) -> float:
    if not values:
        return 0.0

    return sum(values) / len(values)


def total_contract_cost(rows: List[Dict[str, str]]) -> float:
    return sum(to_float(row, "market_price") for row in rows)


def profit_factor(pnls: List[float]) -> Optional[float]:
    gross_profit = sum(value for value in pnls if value > 0)
    gross_loss = abs(sum(value for value in pnls if value < 0))

    if gross_loss == 0:
        return None

    return gross_profit / gross_loss


def format_ratio(value: Optional[float]) -> str:
    if value is None:
        return "inf"

    return f"{value:.2f}"


def max_drawdown(rows: List[Dict[str, str]]) -> float:
    equity = 0.0
    peak = 0.0
    max_drop = 0.0

    for row in sorted(rows, key=lambda item: item.get("timestamp", "")):
        equity += unit_pnl(row)
        peak = max(peak, equity)
        max_drop = max(max_drop, peak - equity)

    return max_drop


def percent(value: float) -> str:
    return f"{value:.1%}"


def bucket_market_price(value: float) -> str:
    if value < 0.30:
        return "<30%"

    if value < 0.40:
        return "30-40%"

    if value < 0.50:
        return "40-50%"

    return "50%+"


def bucket_estimated_ev(value: float) -> str:
    if value < 0.10:
        return "<10%"

    if value < 0.15:
        return "10-15%"

    if value < 0.20:
        return "15-20%"

    return "20%+"


def bucket_seconds_after_start(value: float) -> str:
    if value < 60:
        return "30-60s"

    if value < 120:
        return "60-120s"

    if value < 180:
        return "120-180s"

    return "180s+"


if __name__ == "__main__":
    main()
