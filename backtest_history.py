import argparse
import csv
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests
from dotenv import load_dotenv

from strategies.momentum import estimate_yes_probability


GAMMA_API_BASE = "https://gamma-api.polymarket.com"
CLOB_API_BASE = "https://clob.polymarket.com"
BINANCE_KLINES_URLS = [
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
]

ROUND_SECONDS = 300
KLINE_SECONDS = 60
SETTLEMENT_BUFFER_SECONDS = 600

EV_ALERT_THRESHOLD = 0.15
MIN_ALERT_PRICE = 0.30
MAX_ALERT_PRICE = 0.50
MIN_ONE_MINUTE_MOMENTUM = 0.0003
MIN_FIVE_MINUTE_MOMENTUM = 0.0003
MIN_SECONDS_AFTER_MARKET_START = 30
MIN_SECONDS_TO_MARKET_END = 60

INITIAL_BANKROLL_DOLLARS = 100.0
FIXED_STAKE_DOLLARS = 5.0


@dataclass
class HistoricalMarket:
    slug: str
    question: str
    yes_token_id: str
    no_token_id: str
    final_outcome: str
    start_timestamp: int
    end_timestamp: int


def main() -> None:
    load_dotenv()
    args = parse_args()
    cache_dir = Path(args.cache_dir)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if args.end_ts is not None:
        end_timestamp = align_to_round(args.end_ts)
    else:
        end_timestamp = align_to_round(int(time.time()) - SETTLEMENT_BUFFER_SECONDS)
    start_timestamp = align_to_round(args.start_ts or (end_timestamp - args.days * 86400))

    if start_timestamp >= end_timestamp:
        raise ValueError("start timestamp must be before end timestamp")

    round_starts = list(range(start_timestamp, end_timestamp, ROUND_SECONDS))
    if args.max_markets:
        round_starts = round_starts[-args.max_markets :]

    print(
        f"Backtesting {len(round_starts)} BTC 5m markets from "
        f"{format_ts(round_starts[0])} to {format_ts(round_starts[-1] + ROUND_SECONDS)}"
    )

    session = requests.Session()
    btc_prices = fetch_btc_klines(
        session,
        cache_dir,
        start_timestamp - ROUND_SECONDS - KLINE_SECONDS,
        end_timestamp,
    )
    markets = fetch_markets(session, cache_dir, round_starts, args.sleep_seconds, args.workers)
    preload_price_histories(session, cache_dir, markets, args.sleep_seconds)
    signals = run_backtest(session, cache_dir, markets, btc_prices, args.sleep_seconds)

    write_signals(output_path, signals)
    print(f"Wrote {len(signals)} signal row(s) to {output_path}")
    print_report("event-level", signals)
    print_report("market-level first signal", first_signal_per_market(signals))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Historical approximate backtest for the current BTC 5m EV strategy. "
            "Uses Binance 1m candles and Polymarket CLOB historical prices."
        )
    )
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--start-ts", type=int)
    parser.add_argument("--end-ts", type=int)
    parser.add_argument("--max-markets", type=int)
    parser.add_argument("--cache-dir", default="data/backtest_cache")
    parser.add_argument("--output", default="logs/history_backtest_30d.csv")
    parser.add_argument("--sleep-seconds", type=float, default=0.05)
    parser.add_argument("--workers", type=int, default=6)
    return parser.parse_args()


def fetch_btc_klines(
    session: requests.Session,
    cache_dir: Path,
    start_timestamp: int,
    end_timestamp: int,
) -> Dict[int, float]:
    cache_path = cache_dir / "btc_klines" / f"BTCUSDT_1m_{start_timestamp}_{end_timestamp}.json"
    cached = read_json(cache_path)
    if cached is not None:
        return {int(key): float(value) for key, value in cached.items()}

    prices: Dict[int, float] = {}
    current_ms = start_timestamp * 1000
    end_ms = end_timestamp * 1000

    while current_ms < end_ms:
        params = {
            "symbol": "BTCUSDT",
            "interval": "1m",
            "startTime": current_ms,
            "endTime": end_ms,
            "limit": 1000,
        }
        data = get_first_successful_json(session, BINANCE_KLINES_URLS, params=params)
        if not data:
            break

        for kline in data:
            open_time_seconds = int(kline[0] // 1000)
            close_timestamp = open_time_seconds + KLINE_SECONDS
            prices[close_timestamp] = float(kline[4])

        next_open_ms = int(data[-1][0]) + KLINE_SECONDS * 1000
        if next_open_ms <= current_ms:
            break

        current_ms = next_open_ms

    write_json(cache_path, {str(key): value for key, value in prices.items()})
    return prices


def fetch_markets(
    session: requests.Session,
    cache_dir: Path,
    round_starts: Iterable[int],
    sleep_seconds: float,
    workers: int,
) -> List[HistoricalMarket]:
    round_starts = list(round_starts)
    if workers > 1:
        return fetch_markets_concurrently(cache_dir, round_starts, workers)

    markets = []

    for index, start_timestamp in enumerate(round_starts, 1):
        market = fetch_market(session, cache_dir, start_timestamp)
        if market is not None:
            markets.append(market)

        if index % 100 == 0:
            print(f"Loaded {index} market shells; usable={len(markets)}")

        sleep_if_needed(sleep_seconds)

    return markets


def fetch_markets_concurrently(
    cache_dir: Path,
    round_starts: List[int],
    workers: int,
) -> List[HistoricalMarket]:
    markets = []

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(fetch_market, requests.Session(), cache_dir, start_timestamp): start_timestamp
            for start_timestamp in round_starts
        }
        for index, future in enumerate(as_completed(futures), 1):
            market = future.result()
            if market is not None:
                markets.append(market)

            if index % 100 == 0:
                print(f"Loaded {index} market shells; usable={len(markets)}")

    return sorted(markets, key=lambda market: market.start_timestamp)


def fetch_market(
    session: requests.Session,
    cache_dir: Path,
    start_timestamp: int,
) -> Optional[HistoricalMarket]:
    slug = f"btc-updown-5m-{start_timestamp}"
    cache_path = cache_dir / "events" / f"{slug}.json"
    events = read_json(cache_path)

    if events is None:
        try:
            events = request_json(
                session,
                "GET",
                f"{GAMMA_API_BASE}/events",
                params={"slug": slug, "closed": "true"},
            )
        except requests.RequestException as error:
            print(f"Market fetch failed for {slug}: {error}")
            return None

        write_json(cache_path, events)

    if not events:
        return None

    event = events[0]
    market_data = first_market(event)
    if not market_data:
        return None

    outcomes = parse_json_field(market_data.get("outcomes"))
    token_ids = parse_json_field(market_data.get("clobTokenIds"))
    outcome_prices = parse_json_field(market_data.get("outcomePrices"))

    yes_index = find_outcome_index(outcomes, "Up")
    no_index = find_outcome_index(outcomes, "Down")
    if yes_index is None or no_index is None:
        yes_index = find_outcome_index(outcomes, "Yes")
        no_index = find_outcome_index(outcomes, "No")

    if (
        yes_index is None
        or no_index is None
        or len(token_ids) <= max(yes_index, no_index)
        or len(outcome_prices) != len(outcomes)
    ):
        return None

    final_outcome = normalize_final_outcome(outcomes, outcome_prices)
    if final_outcome not in {"YES", "NO"}:
        return None

    return HistoricalMarket(
        slug=slug,
        question=market_data.get("question", event.get("title", slug)),
        yes_token_id=str(token_ids[yes_index]),
        no_token_id=str(token_ids[no_index]),
        final_outcome=final_outcome,
        start_timestamp=start_timestamp,
        end_timestamp=start_timestamp + ROUND_SECONDS,
    )


def run_backtest(
    session: requests.Session,
    cache_dir: Path,
    markets: List[HistoricalMarket],
    btc_prices: Dict[int, float],
    sleep_seconds: float,
) -> List[Dict[str, Any]]:
    signals: List[Dict[str, Any]] = []

    for index, market in enumerate(markets, 1):
        yes_history = fetch_price_history(session, cache_dir, market.yes_token_id, market.start_timestamp, market.end_timestamp)
        sleep_if_needed(sleep_seconds)
        no_history = fetch_price_history(session, cache_dir, market.no_token_id, market.start_timestamp, market.end_timestamp)
        sleep_if_needed(sleep_seconds)

        last_alert_times: Dict[Tuple[str, str], int] = {}

        for evaluation_timestamp in evaluation_timestamps(market):
            one_minute_start = btc_prices.get(evaluation_timestamp - KLINE_SECONDS)
            latest_price = btc_prices.get(evaluation_timestamp)
            five_minute_start = btc_prices.get(evaluation_timestamp - ROUND_SECONDS)
            if one_minute_start is None or latest_price is None or five_minute_start is None:
                continue

            one_minute_momentum = (latest_price - one_minute_start) / one_minute_start
            five_minute_momentum = (latest_price - five_minute_start) / five_minute_start
            model_yes_probability = estimate_yes_probability(one_minute_momentum)

            maybe_add_signal(
                signals,
                last_alert_times,
                market,
                evaluation_timestamp,
                latest_price,
                "YES",
                latest_price_at_or_before(yes_history, evaluation_timestamp),
                model_yes_probability,
                one_minute_momentum,
                five_minute_momentum,
            )
            maybe_add_signal(
                signals,
                last_alert_times,
                market,
                evaluation_timestamp,
                latest_price,
                "NO",
                latest_price_at_or_before(no_history, evaluation_timestamp),
                1 - model_yes_probability,
                one_minute_momentum,
                five_minute_momentum,
            )

        if index % 100 == 0:
            print(f"Backtested {index}/{len(markets)} markets; signals={len(signals)}")

    return signals


def preload_price_histories(
    session: requests.Session,
    cache_dir: Path,
    markets: List[HistoricalMarket],
    sleep_seconds: float,
) -> None:
    missing_specs = []
    for market in markets:
        for token_id in [market.yes_token_id, market.no_token_id]:
            cache_path = price_history_cache_path(cache_dir, token_id, market.start_timestamp, market.end_timestamp)
            if not cache_path.exists():
                missing_specs.append((token_id, market.start_timestamp, market.end_timestamp))

    if not missing_specs:
        return

    print(f"Preloading {len(missing_specs)} price history file(s)")

    for chunk_index, chunk in enumerate(chunks(missing_specs, 20), 1):
        token_ids = [spec[0] for spec in chunk]
        start_timestamp = min(spec[1] for spec in chunk)
        end_timestamp = max(spec[2] for spec in chunk)

        try:
            data = request_json(
                session,
                "POST",
                f"{CLOB_API_BASE}/batch-prices-history",
                json_body={
                    "markets": token_ids,
                    "start_ts": start_timestamp,
                    "end_ts": end_timestamp,
                    "fidelity": 1,
                },
            )
            histories = data.get("history", {}) if isinstance(data, dict) else {}
            for token_id, market_start, market_end in chunk:
                history = histories.get(token_id, [])
                history = [
                    point
                    for point in history
                    if market_start <= int(point.get("t", 0)) <= market_end
                ]
                write_json(price_history_cache_path(cache_dir, token_id, market_start, market_end), history)
        except requests.RequestException as error:
            print(f"Batch price history failed on chunk {chunk_index}; falling back to single calls: {error}")
            for token_id, market_start, market_end in chunk:
                fetch_price_history(session, cache_dir, token_id, market_start, market_end)
                sleep_if_needed(sleep_seconds)

        if chunk_index % 50 == 0:
            print(f"Preloaded {min(chunk_index * 20, len(missing_specs))}/{len(missing_specs)} price histories")

        sleep_if_needed(sleep_seconds)


def maybe_add_signal(
    signals: List[Dict[str, Any]],
    last_alert_times: Dict[Tuple[str, str], int],
    market: HistoricalMarket,
    evaluation_timestamp: int,
    btc_price: float,
    side: str,
    market_price: Optional[float],
    model_probability: float,
    one_minute_momentum: float,
    five_minute_momentum: float,
) -> None:
    if not passes_filters(
        market,
        evaluation_timestamp,
        side,
        market_price,
        model_probability,
        one_minute_momentum,
        five_minute_momentum,
    ):
        return

    alert_key = (market.slug, side)
    last_alert_time = last_alert_times.get(alert_key)
    if last_alert_time is not None and evaluation_timestamp - last_alert_time < 60:
        return

    last_alert_times[alert_key] = evaluation_timestamp
    assert market_price is not None
    estimated_ev = model_probability - market_price
    result = "win" if side == market.final_outcome else "loss"

    signals.append(
        {
            "timestamp": datetime.fromtimestamp(evaluation_timestamp, timezone.utc).isoformat(),
            "market_slug": market.slug,
            "market_question": market.question,
            "alert_side": side,
            "btc_price": btc_price,
            "market_price": market_price,
            "model_probability": model_probability,
            "estimated_ev": estimated_ev,
            "seconds_after_market_start": evaluation_timestamp - market.start_timestamp,
            "seconds_to_market_end": market.end_timestamp - evaluation_timestamp,
            "one_minute_momentum": one_minute_momentum,
            "five_minute_momentum": five_minute_momentum,
            "final_outcome": market.final_outcome,
            "result": result,
            "unit_pnl": unit_pnl(result, market_price),
            "fixed_stake_pnl": fixed_stake_pnl(result, market_price),
        }
    )


def passes_filters(
    market: HistoricalMarket,
    evaluation_timestamp: int,
    side: str,
    market_price: Optional[float],
    model_probability: float,
    one_minute_momentum: float,
    five_minute_momentum: float,
) -> bool:
    if evaluation_timestamp - market.start_timestamp < MIN_SECONDS_AFTER_MARKET_START:
        return False

    if market.end_timestamp - evaluation_timestamp < MIN_SECONDS_TO_MARKET_END:
        return False

    if market_price is None:
        return False

    if market_price < MIN_ALERT_PRICE or market_price > MAX_ALERT_PRICE:
        return False

    if model_probability - market_price < EV_ALERT_THRESHOLD:
        return False

    if side == "YES":
        return (
            one_minute_momentum >= MIN_ONE_MINUTE_MOMENTUM
            and five_minute_momentum >= MIN_FIVE_MINUTE_MOMENTUM
        )

    return (
        one_minute_momentum <= -MIN_ONE_MINUTE_MOMENTUM
        and five_minute_momentum <= -MIN_FIVE_MINUTE_MOMENTUM
    )


def fetch_price_history(
    session: requests.Session,
    cache_dir: Path,
    token_id: str,
    start_timestamp: int,
    end_timestamp: int,
) -> List[Dict[str, float]]:
    cache_path = price_history_cache_path(cache_dir, token_id, start_timestamp, end_timestamp)
    cached = read_json(cache_path)
    if cached is not None:
        return cached

    try:
        data = request_json(
            session,
            "GET",
            f"{CLOB_API_BASE}/prices-history",
            params={
                "market": token_id,
                "startTs": start_timestamp,
                "endTs": end_timestamp,
                "fidelity": 1,
            },
        )
    except requests.RequestException as error:
        print(f"Price history fetch failed for {token_id}: {error}")
        return []

    history = data.get("history", []) if isinstance(data, dict) else []
    write_json(cache_path, history)
    return history


def price_history_cache_path(
    cache_dir: Path,
    token_id: str,
    start_timestamp: int,
    end_timestamp: int,
) -> Path:
    return cache_dir / "price_history" / f"{token_id}_{start_timestamp}_{end_timestamp}.json"


def latest_price_at_or_before(history: List[Dict[str, float]], timestamp: int) -> Optional[float]:
    candidate = None
    for point in history:
        point_timestamp = int(point.get("t", 0))
        if point_timestamp <= timestamp:
            candidate = point
        else:
            break

    if not candidate:
        return None

    if timestamp - int(candidate.get("t", 0)) > 90:
        return None

    return float(candidate["p"])


def evaluation_timestamps(market: HistoricalMarket) -> List[int]:
    return [
        timestamp
        for timestamp in range(market.start_timestamp + KLINE_SECONDS, market.end_timestamp, KLINE_SECONDS)
        if timestamp - market.start_timestamp >= MIN_SECONDS_AFTER_MARKET_START
        and market.end_timestamp - timestamp >= MIN_SECONDS_TO_MARKET_END
    ]


def write_signals(output_path: Path, rows: List[Dict[str, Any]]) -> None:
    fieldnames = [
        "timestamp",
        "market_slug",
        "market_question",
        "alert_side",
        "btc_price",
        "market_price",
        "model_probability",
        "estimated_ev",
        "seconds_after_market_start",
        "seconds_to_market_end",
        "one_minute_momentum",
        "five_minute_momentum",
        "final_outcome",
        "result",
        "unit_pnl",
        "fixed_stake_pnl",
    ]
    with output_path.open("w", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def print_report(label: str, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        print(f"{label}: n=0")
        return

    wins = [row for row in rows if row["result"] == "win"]
    unit_pnls = [float(row["unit_pnl"]) for row in rows]
    fixed_pnls = [float(row["fixed_stake_pnl"]) for row in rows]
    total_cost = sum(float(row["market_price"]) for row in rows)
    win_rate = len(wins) / len(rows)
    avg_price = average([float(row["market_price"]) for row in rows])
    total_unit_pnl = sum(unit_pnls)
    fixed_profit = sum(fixed_pnls)

    print(
        f"{label}: n={len(rows)} wins={len(wins)} losses={len(rows) - len(wins)} "
        f"win_rate={percent(win_rate)} avg_price={avg_price:.3f} "
        f"realized_edge={percent(win_rate - avg_price)} "
        f"total_pnl={total_unit_pnl:.3f} avg_pnl={average(unit_pnls):.3f} "
        f"cost_roi={percent(total_unit_pnl / total_cost if total_cost else 0)} "
        f"profit_factor={format_ratio(profit_factor(unit_pnls))} "
        f"${FIXED_STAKE_DOLLARS:.0f}_stake_profit={fixed_profit:.2f} "
        f"${FIXED_STAKE_DOLLARS:.0f}_stake_final={INITIAL_BANKROLL_DOLLARS + fixed_profit:.2f}"
    )


def first_signal_per_market(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["market_slug"], []).append(row)

    return sorted(
        [sorted(market_rows, key=lambda item: item["timestamp"])[0] for market_rows in grouped.values()],
        key=lambda item: item["timestamp"],
    )


def unit_pnl(result: str, market_price: float) -> float:
    if result == "win":
        return 1 - market_price

    return -market_price


def fixed_stake_pnl(result: str, market_price: float) -> float:
    if market_price <= 0:
        return 0.0

    if result == "win":
        return FIXED_STAKE_DOLLARS * ((1 / market_price) - 1)

    return -FIXED_STAKE_DOLLARS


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


def normalize_final_outcome(outcomes: List[Any], outcome_prices: List[Any]) -> str:
    prices = [float(price) for price in outcome_prices]
    winner_index = max(range(len(prices)), key=lambda index: prices[index])
    if prices[winner_index] < 0.9:
        return ""

    outcome = str(outcomes[winner_index]).strip().lower()
    if outcome in {"up", "yes"}:
        return "YES"

    if outcome in {"down", "no"}:
        return "NO"

    return outcome.upper()


def get_first_successful_json(
    session: requests.Session,
    urls: List[str],
    params: Optional[Dict[str, Any]] = None,
) -> Any:
    last_error = None
    for url in urls:
        try:
            return request_json(session, "GET", url, params=params)
        except requests.RequestException as error:
            last_error = error

    if last_error:
        raise last_error

    raise RuntimeError("no URLs provided")


def request_json(
    session: requests.Session,
    method: str,
    url: str,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
) -> Any:
    for attempt in range(3):
        try:
            response = session.request(method, url, params=params, json=json_body, timeout=20)
            response.raise_for_status()
            return response.json()
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))

    raise RuntimeError("unreachable")


def first_market(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    markets = event.get("markets", [])
    if not markets:
        return None

    return markets[0]


def parse_json_field(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value

    if isinstance(value, str):
        return json.loads(value)

    return []


def find_outcome_index(outcomes: List[Any], name: str) -> Optional[int]:
    for index, outcome in enumerate(outcomes):
        if str(outcome).lower() == name.lower():
            return index

    return None


def read_json(path: Path) -> Optional[Any]:
    if not path.exists():
        return None

    with path.open("r") as json_file:
        return json.load(json_file)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w") as json_file:
        json.dump(value, json_file)
    tmp_path.replace(path)


def chunks(values: List[Any], size: int) -> Iterable[List[Any]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def align_to_round(timestamp: int) -> int:
    return (timestamp // ROUND_SECONDS) * ROUND_SECONDS


def average(values: List[float]) -> float:
    if not values:
        return 0.0

    return sum(values) / len(values)


def percent(value: float) -> str:
    return f"{value:.1%}"


def format_ts(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def sleep_if_needed(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


if __name__ == "__main__":
    main()
