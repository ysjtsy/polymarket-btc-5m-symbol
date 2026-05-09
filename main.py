import asyncio
from datetime import datetime
from dataclasses import dataclass
from time import monotonic
from typing import List, Optional, Tuple

from strategies.ev import EvResult, calculate_ev
from strategies.momentum import MomentumSignal, PriceWindow
from utils.binance import btc_trade_prices
from utils.config import load_settings
from utils.csv_logger import CsvLogger, format_float
from utils.polymarket import PolymarketClient, PolymarketMarket
from utils.telegram import TelegramNotifier


ALERT_FIELDNAMES = [
    "timestamp",
    "strategy_version",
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
]

SHADOW_ALERT_FIELDNAMES = ALERT_FIELDNAMES[:-1] + ["shadow_reason", "result"]

CANDIDATE_ALERT_FIELDNAMES = ALERT_FIELDNAMES[:-1] + [
    "candidate_reason",
    "missed_official_rules",
    "ev_above_candidate_threshold",
    "ev_above_alert_threshold",
    "price_within_candidate_range",
    "price_within_alert_range",
    "direction_matched",
    "momentum_strength_ok",
    "result",
]

SCAN_FIELDNAMES = [
    "timestamp",
    "strategy_version",
    "btc_price",
    "market_slug",
    "yes_price",
    "no_price",
    "model_yes_probability",
    "yes_ev",
    "no_ev",
    "one_minute_momentum",
    "five_minute_momentum",
    "seconds_after_market_start",
    "seconds_to_market_end",
    "skip_reason",
]

FILLABILITY_FIELDNAMES = [
    "alert_timestamp",
    "strategy_version",
    "check_timestamp",
    "delay_seconds",
    "market_slug",
    "market_question",
    "alert_side",
    "token_id",
    "alert_market_price",
    "alert_model_probability",
    "alert_estimated_ev",
    "checked_midpoint",
    "checked_best_bid",
    "checked_best_bid_size",
    "checked_best_ask",
    "checked_best_ask_size",
    "checked_spread",
    "best_ask_ev",
    "best_ask_price_in_range",
    "best_ask_ev_still_above_threshold",
    "best_ask_still_actionable",
    "seconds_after_alert",
    "seconds_to_market_end",
    "check_error",
]


@dataclass
class AlertFilters:
    min_seconds_after_market_start: int
    min_seconds_to_market_end: int
    min_alert_price: float
    max_alert_price: float
    min_one_minute_momentum: float
    min_five_minute_momentum: float
    max_alert_contract_price: float


@dataclass
class ShadowFilters:
    enabled: bool
    ev_threshold: float
    max_contract_price: float
    cooldown_seconds: int


@dataclass
class CandidateFilters:
    enabled: bool
    ev_threshold: float
    min_contract_price: float
    max_contract_price: float
    cooldown_seconds: int


@dataclass
class PendingFillabilityCheck:
    alert_timestamp: datetime
    strategy_version: str
    due_time: float
    delay_seconds: int
    market_slug: str
    market_question: str
    alert_side: str
    token_id: str
    alert_market_price: float
    alert_model_probability: float
    alert_estimated_ev: float
    market_end_timestamp: int


def print_startup_message() -> None:
    print("EV Bot Phase 1: signal-only mode", flush=True)
    print("No automatic trading. Console alerts only.\n", flush=True)


def print_status(
    price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: Optional[PolymarketMarket],
    skip_reason: str,
) -> None:
    now = datetime.now().strftime("%H:%M:%S")
    probability_text = f"{one_minute_signal.yes_probability:.1%}"
    one_minute_move_text = f"{one_minute_signal.move_percent:+.3%}"
    five_minute_move_text = f"{five_minute_signal.move_percent:+.3%}"

    if market is None:
        print(
            f"[{now}] BTC ${price:,.2f} | 1m {one_minute_move_text} / 5m {five_minute_move_text} | "
            f"model YES {probability_text} | market not found yet",
            flush=True,
        )
        return

    yes_price = format_price(market.yes_price)
    no_price = format_price(market.no_price)
    remaining_seconds = seconds_to_market_end(market)
    skip_text = f" | skip: {skip_reason}" if skip_reason else ""
    print(
        f"[{now}] BTC ${price:,.2f} | 1m {one_minute_move_text} / 5m {five_minute_move_text} | "
        f"model YES {probability_text} | "
        f"YES {yes_price} / NO {no_price} | {remaining_seconds:.0f}s left | {market.slug}{skip_text}",
        flush=True,
    )


def print_alert(
    outcome: str,
    market: PolymarketMarket,
    ev: float,
    model_probability: float,
    market_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
) -> None:
    now = datetime.now().strftime("%H:%M:%S")
    print("\n" + "=" * 72, flush=True)
    print(f"[{now}] EV ALERT: {outcome}", flush=True)
    print(f"Market: {market.question}", flush=True)
    print(
        f"BTC 1m move: ${one_minute_signal.first_price:,.2f} -> "
        f"${one_minute_signal.latest_price:,.2f} ({one_minute_signal.move_percent:+.3%})",
        flush=True,
    )
    print(
        f"BTC 5m move: ${five_minute_signal.first_price:,.2f} -> "
        f"${five_minute_signal.latest_price:,.2f} ({five_minute_signal.move_percent:+.3%})",
        flush=True,
    )
    print(
        f"Model note: 1m momentum sets YES to {one_minute_signal.yes_probability:.1%}; "
        f"NO is {1 - one_minute_signal.yes_probability:.1%}.",
        flush=True,
    )
    print(f"Model probability: {model_probability:.1%}", flush=True)
    print(f"Market price:       {market_price:.1%}", flush=True)
    print(f"Estimated EV:       {ev:.1%}", flush=True)
    print("Why: EV = model probability - market price.", flush=True)
    print("=" * 72 + "\n", flush=True)


def format_price(price: Optional[float]) -> str:
    if price is None:
        return "n/a"

    return f"{price:.1%}"


async def main() -> None:
    settings = load_settings()
    one_minute_price_window = PriceWindow(settings.momentum_window_seconds)
    five_minute_price_window = PriceWindow(settings.five_minute_momentum_window_seconds)
    polymarket = PolymarketClient(settings.gamma_api_base, settings.clob_api_base)
    telegram_notifier = TelegramNotifier(
        enabled=settings.telegram_alerts_enabled,
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        timeout_seconds=settings.telegram_timeout_seconds,
    )
    alert_logger = CsvLogger(settings.alert_log_path, ALERT_FIELDNAMES)
    shadow_logger = CsvLogger(settings.shadow_alert_log_path, SHADOW_ALERT_FIELDNAMES) if settings.log_shadow_alerts else None
    candidate_logger = (
        CsvLogger(settings.candidate_alert_log_path, CANDIDATE_ALERT_FIELDNAMES)
        if settings.log_candidate_alerts
        else None
    )
    scan_logger = CsvLogger(settings.scan_log_path, SCAN_FIELDNAMES) if settings.log_scans else None
    fillability_logger = (
        CsvLogger(settings.fillability_log_path, FILLABILITY_FIELDNAMES)
        if settings.log_fillability_checks
        else None
    )
    alert_filters = AlertFilters(
        min_seconds_after_market_start=settings.min_seconds_after_market_start,
        min_seconds_to_market_end=settings.min_seconds_to_market_end,
        min_alert_price=settings.min_alert_price,
        max_alert_price=settings.max_alert_price,
        min_one_minute_momentum=settings.min_one_minute_momentum,
        min_five_minute_momentum=settings.min_five_minute_momentum,
        max_alert_contract_price=settings.max_alert_contract_price,
    )
    shadow_filters = ShadowFilters(
        enabled=settings.log_shadow_alerts,
        ev_threshold=settings.shadow_ev_alert_threshold,
        max_contract_price=settings.shadow_max_alert_contract_price,
        cooldown_seconds=settings.shadow_alert_cooldown_seconds,
    )
    candidate_filters = CandidateFilters(
        enabled=settings.log_candidate_alerts,
        ev_threshold=settings.candidate_ev_threshold,
        min_contract_price=settings.candidate_min_contract_price,
        max_contract_price=settings.candidate_max_contract_price,
        cooldown_seconds=settings.candidate_alert_cooldown_seconds,
    )

    market = None
    last_market_refresh = 0.0
    last_scan_log_time = 0.0
    last_alert_times = {}
    last_shadow_alert_times = {}
    last_candidate_alert_times = {}
    pending_fillability_checks: List[PendingFillabilityCheck] = []

    print_startup_message()

    async for price in btc_trade_prices(
        settings.binance_ws_url,
        settings.binance_rest_price_url,
        settings.rest_price_poll_seconds,
        settings.rest_price_retry_seconds,
    ):
        one_minute_price_window.add_price(price)
        five_minute_price_window.add_price(price)
        one_minute_signal = one_minute_price_window.signal()
        five_minute_signal = five_minute_price_window.signal()
        if one_minute_signal is None or five_minute_signal is None:
            continue

        process_due_fillability_checks(
            fillability_logger,
            polymarket,
            alert_filters,
            settings.ev_alert_threshold,
            pending_fillability_checks,
        )

        if monotonic() - last_market_refresh > settings.polymarket_refresh_seconds:
            try:
                market = polymarket.get_current_btc_5m_market()
                last_market_refresh = monotonic()
            except Exception as error:
                print(f"Polymarket refresh failed: {error}", flush=True)

        if market is None:
            print_status(price, one_minute_signal, five_minute_signal, market, "")
            last_scan_log_time = maybe_write_scan_log(
                scan_logger,
                last_scan_log_time,
                settings.scan_log_every_seconds,
                datetime.now(),
                settings.strategy_version,
                price,
                one_minute_signal,
                five_minute_signal,
                None,
                None,
                None,
                "",
            )
            continue

        yes_ev, no_ev = calculate_market_evs(market, one_minute_signal.yes_probability)
        market_skip_reason = get_market_skip_reason(market, alert_filters)
        display_skip_reason = market_skip_reason or get_outcome_skip_summary(
            market,
            one_minute_signal,
            five_minute_signal,
            alert_filters,
        )
        print_status(price, one_minute_signal, five_minute_signal, market, display_skip_reason)
        yes_alert, no_alert = check_for_alerts(
            market=market,
            one_minute_signal=one_minute_signal,
            five_minute_signal=five_minute_signal,
            yes_ev=yes_ev,
            no_ev=no_ev,
            market_skip_reason=market_skip_reason,
            alert_filters=alert_filters,
            threshold=settings.ev_alert_threshold,
            cooldown_seconds=settings.alert_cooldown_seconds,
            last_alert_times=last_alert_times,
        )
        write_alert_logs(
            alert_logger,
            datetime.now(),
            settings.strategy_version,
            price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            no_ev,
            yes_alert,
            no_alert,
        )
        schedule_fillability_checks(
            fillability_logger,
            pending_fillability_checks,
            settings.fillability_check_delays_seconds,
            datetime.now(),
            settings.strategy_version,
            market,
            yes_ev,
            no_ev,
            yes_alert,
            no_alert,
        )
        send_telegram_alerts(
            telegram_notifier,
            settings.strategy_version,
            market,
            yes_ev,
            no_ev,
            one_minute_signal,
            five_minute_signal,
            yes_alert,
            no_alert,
        )
        yes_shadow_logged, no_shadow_logged = write_shadow_alert_logs(
            shadow_logger,
            shadow_filters,
            datetime.now(),
            settings.strategy_version,
            price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            no_ev,
            yes_alert,
            no_alert,
            market_skip_reason,
            alert_filters,
            settings.ev_alert_threshold,
            last_shadow_alert_times,
        )
        write_candidate_alert_logs(
            candidate_logger,
            candidate_filters,
            datetime.now(),
            settings.strategy_version,
            price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            no_ev,
            yes_alert,
            no_alert,
            yes_shadow_logged,
            no_shadow_logged,
            market_skip_reason,
            alert_filters,
            shadow_filters,
            settings.ev_alert_threshold,
            last_candidate_alert_times,
        )
        last_scan_log_time = maybe_write_scan_log(
            scan_logger,
            last_scan_log_time,
            settings.scan_log_every_seconds,
            datetime.now(),
            settings.strategy_version,
            price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            no_ev,
            display_skip_reason,
        )


def write_alert_logs(
    alert_logger: CsvLogger,
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    yes_alert: bool,
    no_alert: bool,
) -> None:
    if yes_alert and yes_ev is not None:
        alert_logger.write_row(
            build_alert_log_row(
                timestamp,
                strategy_version,
                btc_price,
                one_minute_signal,
                five_minute_signal,
                market,
                yes_ev,
                "YES",
            )
        )

    if no_alert and no_ev is not None:
        alert_logger.write_row(
            build_alert_log_row(
                timestamp,
                strategy_version,
                btc_price,
                one_minute_signal,
                five_minute_signal,
                market,
                no_ev,
                "NO",
            )
        )


def send_telegram_alerts(
    telegram_notifier: TelegramNotifier,
    strategy_version: str,
    market: PolymarketMarket,
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    yes_alert: bool,
    no_alert: bool,
) -> None:
    if yes_alert and yes_ev is not None:
        telegram_notifier.send_alert(
            strategy_version=strategy_version,
            market=market,
            alert_side="YES",
            ev_result=yes_ev,
            one_minute_signal=one_minute_signal,
            five_minute_signal=five_minute_signal,
        )

    if no_alert and no_ev is not None:
        telegram_notifier.send_alert(
            strategy_version=strategy_version,
            market=market,
            alert_side="NO",
            ev_result=no_ev,
            one_minute_signal=one_minute_signal,
            five_minute_signal=five_minute_signal,
        )


def schedule_fillability_checks(
    fillability_logger: Optional[CsvLogger],
    pending_checks: List[PendingFillabilityCheck],
    check_delays_seconds: List[int],
    alert_timestamp: datetime,
    strategy_version: str,
    market: PolymarketMarket,
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    yes_alert: bool,
    no_alert: bool,
) -> None:
    if fillability_logger is None:
        return

    if yes_alert and yes_ev is not None:
        add_fillability_checks(
            pending_checks,
            check_delays_seconds,
            alert_timestamp,
            strategy_version,
            market,
            "YES",
            market.yes_token_id,
            yes_ev,
        )

    if no_alert and no_ev is not None:
        add_fillability_checks(
            pending_checks,
            check_delays_seconds,
            alert_timestamp,
            strategy_version,
            market,
            "NO",
            market.no_token_id,
            no_ev,
        )


def add_fillability_checks(
    pending_checks: List[PendingFillabilityCheck],
    check_delays_seconds: List[int],
    alert_timestamp: datetime,
    strategy_version: str,
    market: PolymarketMarket,
    alert_side: str,
    token_id: str,
    ev_result: EvResult,
) -> None:
    now = monotonic()
    for delay_seconds in check_delays_seconds:
        pending_checks.append(
            PendingFillabilityCheck(
                alert_timestamp=alert_timestamp,
                strategy_version=strategy_version,
                due_time=now + delay_seconds,
                delay_seconds=delay_seconds,
                market_slug=market.slug,
                market_question=market.question,
                alert_side=alert_side,
                token_id=token_id,
                alert_market_price=ev_result.market_price,
                alert_model_probability=ev_result.model_probability,
                alert_estimated_ev=ev_result.ev,
                market_end_timestamp=market.end_timestamp,
            )
        )


def process_due_fillability_checks(
    fillability_logger: Optional[CsvLogger],
    polymarket: PolymarketClient,
    alert_filters: AlertFilters,
    ev_threshold: float,
    pending_checks: List[PendingFillabilityCheck],
) -> None:
    if fillability_logger is None or not pending_checks:
        return

    now = monotonic()
    due_checks = [check for check in pending_checks if check.due_time <= now]
    if not due_checks:
        return

    pending_checks[:] = [check for check in pending_checks if check.due_time > now]
    for check in due_checks:
        fillability_logger.write_row(
            build_fillability_check_row(
                polymarket,
                alert_filters,
                ev_threshold,
                check,
            )
        )


def build_fillability_check_row(
    polymarket: PolymarketClient,
    alert_filters: AlertFilters,
    ev_threshold: float,
    check: PendingFillabilityCheck,
) -> dict:
    check_timestamp = datetime.now()
    seconds_after_alert = (check_timestamp - check.alert_timestamp).total_seconds()
    seconds_to_end = check.market_end_timestamp - check_timestamp.timestamp()
    base_row = {
        "alert_timestamp": check.alert_timestamp.isoformat(timespec="seconds"),
        "strategy_version": check.strategy_version,
        "check_timestamp": check_timestamp.isoformat(timespec="seconds"),
        "delay_seconds": check.delay_seconds,
        "market_slug": check.market_slug,
        "market_question": check.market_question,
        "alert_side": check.alert_side,
        "token_id": check.token_id,
        "alert_market_price": format_float(check.alert_market_price),
        "alert_model_probability": format_float(check.alert_model_probability),
        "alert_estimated_ev": format_float(check.alert_estimated_ev),
        "seconds_after_alert": format_float(seconds_after_alert),
        "seconds_to_market_end": format_float(seconds_to_end),
        "check_error": "",
    }

    try:
        snapshot = polymarket.get_order_book_snapshot(check.token_id)
    except Exception as error:
        base_row.update(empty_fillability_values())
        base_row["check_error"] = str(error)
        return base_row

    best_ask_ev = None
    best_ask_price_in_range = False
    best_ask_ev_still_above_threshold = False
    best_ask_still_actionable = False

    if snapshot.best_ask is not None:
        best_ask_ev = check.alert_model_probability - snapshot.best_ask
        best_ask_price_in_range = (
            alert_filters.min_alert_price <= snapshot.best_ask <= alert_filters.max_alert_price
        )
        best_ask_ev_still_above_threshold = best_ask_ev >= ev_threshold
        best_ask_still_actionable = best_ask_price_in_range and best_ask_ev_still_above_threshold

    spread = None
    if snapshot.best_bid is not None and snapshot.best_ask is not None:
        spread = snapshot.best_ask - snapshot.best_bid

    base_row.update(
        {
            "checked_midpoint": format_optional_float(snapshot.midpoint),
            "checked_best_bid": format_optional_float(snapshot.best_bid),
            "checked_best_bid_size": format_optional_float(snapshot.best_bid_size),
            "checked_best_ask": format_optional_float(snapshot.best_ask),
            "checked_best_ask_size": format_optional_float(snapshot.best_ask_size),
            "checked_spread": format_optional_float(spread),
            "best_ask_ev": format_optional_float(best_ask_ev),
            "best_ask_price_in_range": best_ask_price_in_range,
            "best_ask_ev_still_above_threshold": best_ask_ev_still_above_threshold,
            "best_ask_still_actionable": best_ask_still_actionable,
        }
    )
    return base_row


def empty_fillability_values() -> dict:
    return {
        "checked_midpoint": "",
        "checked_best_bid": "",
        "checked_best_bid_size": "",
        "checked_best_ask": "",
        "checked_best_ask_size": "",
        "checked_spread": "",
        "best_ask_ev": "",
        "best_ask_price_in_range": False,
        "best_ask_ev_still_above_threshold": False,
        "best_ask_still_actionable": False,
    }


def write_shadow_alert_logs(
    shadow_logger: Optional[CsvLogger],
    shadow_filters: ShadowFilters,
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    yes_alert: bool,
    no_alert: bool,
    market_skip_reason: str,
    alert_filters: AlertFilters,
    alert_threshold: float,
    last_shadow_alert_times: dict,
) -> Tuple[bool, bool]:
    yes_logged = False
    no_logged = False

    if shadow_logger is None or not shadow_filters.enabled or market_skip_reason:
        return yes_logged, no_logged

    if not yes_alert and yes_ev is not None:
        yes_logged = maybe_write_shadow_alert_log(
            shadow_logger,
            shadow_filters,
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            "YES",
            market.yes_price,
            alert_filters,
            alert_threshold,
            last_shadow_alert_times,
        )

    if not no_alert and no_ev is not None:
        no_logged = maybe_write_shadow_alert_log(
            shadow_logger,
            shadow_filters,
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            no_ev,
            "NO",
            market.no_price,
            alert_filters,
            alert_threshold,
            last_shadow_alert_times,
        )

    return yes_logged, no_logged


def maybe_write_shadow_alert_log(
    shadow_logger: CsvLogger,
    shadow_filters: ShadowFilters,
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    ev_result: EvResult,
    alert_side: str,
    market_price: Optional[float],
    alert_filters: AlertFilters,
    alert_threshold: float,
    last_shadow_alert_times: dict,
) -> bool:
    if ev_result.ev < shadow_filters.ev_threshold:
        return False

    if market_price is None or market_price > shadow_filters.max_contract_price:
        return False

    if alert_side == "YES" and not is_yes_trend(one_minute_signal, five_minute_signal):
        return False

    if alert_side == "NO" and not is_no_trend(one_minute_signal, five_minute_signal):
        return False

    missed_rules = summarize_official_missed_rules(
        alert_side,
        market_price,
        ev_result.ev,
        one_minute_signal,
        five_minute_signal,
        alert_filters,
        alert_threshold,
    )
    if not missed_rules:
        return False

    outcome = f"{alert_side} / {'UP' if alert_side == 'YES' else 'DOWN'}"
    if not should_alert(
        market.slug,
        outcome,
        ev_result.ev,
        shadow_filters.ev_threshold,
        shadow_filters.cooldown_seconds,
        last_shadow_alert_times,
    ):
        return False

    shadow_logger.write_row(
        build_shadow_alert_log_row(
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            ev_result,
            alert_side,
            (
                f"shadow only: edge >= {shadow_filters.ev_threshold:.0%}, "
                f"price <= {shadow_filters.max_contract_price:.0%}, direction matched; "
                f"missed official: {missed_rules}"
            ),
        )
    )
    return True


def write_candidate_alert_logs(
    candidate_logger: Optional[CsvLogger],
    candidate_filters: CandidateFilters,
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    yes_alert: bool,
    no_alert: bool,
    yes_shadow_logged: bool,
    no_shadow_logged: bool,
    market_skip_reason: str,
    alert_filters: AlertFilters,
    shadow_filters: ShadowFilters,
    alert_threshold: float,
    last_candidate_alert_times: dict,
) -> None:
    if candidate_logger is None or not candidate_filters.enabled or market_skip_reason:
        return

    if not yes_alert and not yes_shadow_logged and yes_ev is not None:
        maybe_write_candidate_alert_log(
            candidate_logger,
            candidate_filters,
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            "YES",
            market.yes_price,
            alert_filters,
            shadow_filters,
            alert_threshold,
            last_candidate_alert_times,
        )

    if not no_alert and not no_shadow_logged and no_ev is not None:
        maybe_write_candidate_alert_log(
            candidate_logger,
            candidate_filters,
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            no_ev,
            "NO",
            market.no_price,
            alert_filters,
            shadow_filters,
            alert_threshold,
            last_candidate_alert_times,
        )


def maybe_write_candidate_alert_log(
    candidate_logger: CsvLogger,
    candidate_filters: CandidateFilters,
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    ev_result: EvResult,
    alert_side: str,
    market_price: Optional[float],
    alert_filters: AlertFilters,
    shadow_filters: ShadowFilters,
    alert_threshold: float,
    last_candidate_alert_times: dict,
) -> bool:
    if market_price is None:
        return False

    if ev_result.ev < candidate_filters.ev_threshold:
        return False

    if not candidate_filters.min_contract_price <= market_price <= candidate_filters.max_contract_price:
        return False

    if qualifies_shadow_alert(
        alert_side,
        market_price,
        ev_result.ev,
        one_minute_signal,
        five_minute_signal,
        shadow_filters,
    ):
        return False

    missed_rules = summarize_official_missed_rules(
        alert_side,
        market_price,
        ev_result.ev,
        one_minute_signal,
        five_minute_signal,
        alert_filters,
        alert_threshold,
    )
    if not missed_rules:
        return False

    outcome = f"{alert_side} / {'UP' if alert_side == 'YES' else 'DOWN'}"
    if not should_alert(
        market.slug,
        outcome,
        ev_result.ev,
        candidate_filters.ev_threshold,
        candidate_filters.cooldown_seconds,
        last_candidate_alert_times,
    ):
        return False

    candidate_logger.write_row(
        build_candidate_alert_log_row(
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            ev_result,
            alert_side,
            missed_rules,
            candidate_filters,
            alert_filters,
            alert_threshold,
        )
    )
    return True


def maybe_write_scan_log(
    scan_logger: Optional[CsvLogger],
    last_scan_log_time: float,
    scan_log_every_seconds: int,
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: Optional[PolymarketMarket],
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    skip_reason: str,
) -> float:
    if scan_logger is None:
        return last_scan_log_time

    now = monotonic()
    if now - last_scan_log_time < scan_log_every_seconds:
        return last_scan_log_time

    scan_logger.write_row(
        build_scan_log_row(
            timestamp,
            strategy_version,
            btc_price,
            one_minute_signal,
            five_minute_signal,
            market,
            yes_ev,
            no_ev,
            skip_reason,
        )
    )
    return now


def check_for_alerts(
    market: PolymarketMarket,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    market_skip_reason: str,
    alert_filters: AlertFilters,
    threshold: float,
    cooldown_seconds: int,
    last_alert_times: dict,
) -> Tuple[bool, bool]:
    yes_alert = False
    no_alert = False

    if market_skip_reason:
        return yes_alert, no_alert

    if yes_ev is not None:
        yes_skip_reason = get_outcome_skip_reason("YES", market.yes_price, one_minute_signal, five_minute_signal, alert_filters)
        if not yes_skip_reason and should_alert(market.slug, yes_ev.outcome, yes_ev.ev, threshold, cooldown_seconds, last_alert_times):
            yes_alert = True
            print_alert(
                yes_ev.outcome,
                market,
                yes_ev.ev,
                yes_ev.model_probability,
                yes_ev.market_price,
                one_minute_signal,
                five_minute_signal,
            )

    if no_ev is not None:
        no_skip_reason = get_outcome_skip_reason("NO", market.no_price, one_minute_signal, five_minute_signal, alert_filters)
        if not no_skip_reason and should_alert(market.slug, no_ev.outcome, no_ev.ev, threshold, cooldown_seconds, last_alert_times):
            no_alert = True
            print_alert(
                no_ev.outcome,
                market,
                no_ev.ev,
                no_ev.model_probability,
                no_ev.market_price,
                one_minute_signal,
                five_minute_signal,
            )

    return yes_alert, no_alert


def calculate_market_evs(
    market: PolymarketMarket,
    yes_probability: float,
) -> Tuple[Optional[EvResult], Optional[EvResult]]:
    yes_ev = None
    no_ev = None

    if market.yes_price is not None:
        yes_ev = calculate_ev("YES / UP", yes_probability, market.yes_price)

    if market.no_price is not None:
        no_probability = 1 - yes_probability
        no_ev = calculate_ev("NO / DOWN", no_probability, market.no_price)

    return yes_ev, no_ev


def build_alert_log_row(
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    ev_result: EvResult,
    alert_side: str,
) -> dict:
    return {
        "timestamp": timestamp.isoformat(timespec="seconds"),
        "strategy_version": strategy_version,
        "market_slug": market.slug,
        "market_question": market.question,
        "alert_side": alert_side,
        "btc_price": format_float(btc_price),
        "market_price": format_float(ev_result.market_price),
        "model_probability": format_float(ev_result.model_probability),
        "estimated_ev": format_float(ev_result.ev),
        "seconds_after_market_start": format_float(seconds_after_market_start(market)),
        "seconds_to_market_end": format_float(seconds_to_market_end(market)),
        "one_minute_momentum": format_float(one_minute_signal.move_percent),
        "five_minute_momentum": format_float(five_minute_signal.move_percent),
        "final_outcome": "",
        "result": "",
    }


def build_shadow_alert_log_row(
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    ev_result: EvResult,
    alert_side: str,
    shadow_reason: str,
) -> dict:
    row = build_alert_log_row(
        timestamp,
        strategy_version,
        btc_price,
        one_minute_signal,
        five_minute_signal,
        market,
        ev_result,
        alert_side,
    )
    row["shadow_reason"] = shadow_reason
    return row


def build_candidate_alert_log_row(
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: PolymarketMarket,
    ev_result: EvResult,
    alert_side: str,
    missed_rules: str,
    candidate_filters: CandidateFilters,
    alert_filters: AlertFilters,
    alert_threshold: float,
) -> dict:
    row = build_alert_log_row(
        timestamp,
        strategy_version,
        btc_price,
        one_minute_signal,
        five_minute_signal,
        market,
        ev_result,
        alert_side,
    )
    row["candidate_reason"] = (
        f"near miss: edge >= {candidate_filters.ev_threshold:.0%}, "
        f"price {candidate_filters.min_contract_price:.0%}-"
        f"{candidate_filters.max_contract_price:.0%}"
    )
    row["missed_official_rules"] = missed_rules
    row["ev_above_candidate_threshold"] = ev_result.ev >= candidate_filters.ev_threshold
    row["ev_above_alert_threshold"] = ev_result.ev >= alert_threshold
    row["price_within_candidate_range"] = (
        candidate_filters.min_contract_price <= ev_result.market_price <= candidate_filters.max_contract_price
    )
    row["price_within_alert_range"] = is_price_within_alert_range(ev_result.market_price, alert_filters)
    row["direction_matched"] = is_direction_matched(alert_side, one_minute_signal, five_minute_signal)
    row["momentum_strength_ok"] = is_momentum_strength_ok(alert_side, one_minute_signal, five_minute_signal, alert_filters)
    return row


def build_scan_log_row(
    timestamp: datetime,
    strategy_version: str,
    btc_price: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    market: Optional[PolymarketMarket],
    yes_ev: Optional[EvResult],
    no_ev: Optional[EvResult],
    skip_reason: str,
) -> dict:
    return {
        "timestamp": timestamp.isoformat(timespec="seconds"),
        "strategy_version": strategy_version,
        "btc_price": format_float(btc_price),
        "market_slug": market.slug if market else "",
        "yes_price": format_optional_float(market.yes_price if market else None),
        "no_price": format_optional_float(market.no_price if market else None),
        "model_yes_probability": format_float(one_minute_signal.yes_probability),
        "yes_ev": format_optional_float(yes_ev.ev if yes_ev else None),
        "no_ev": format_optional_float(no_ev.ev if no_ev else None),
        "one_minute_momentum": format_float(one_minute_signal.move_percent),
        "five_minute_momentum": format_float(five_minute_signal.move_percent),
        "seconds_after_market_start": format_optional_float(
            seconds_after_market_start(market) if market else None
        ),
        "seconds_to_market_end": format_optional_float(seconds_to_market_end(market) if market else None),
        "skip_reason": skip_reason,
    }


def format_optional_float(value: Optional[float]) -> str:
    if value is None:
        return ""

    return format_float(value)


def get_market_skip_reason(market: PolymarketMarket, alert_filters: AlertFilters) -> str:
    elapsed_seconds = seconds_after_market_start(market)
    if elapsed_seconds < alert_filters.min_seconds_after_market_start:
        return f"market just started ({elapsed_seconds:.0f}s elapsed)"

    remaining_seconds = seconds_to_market_end(market)
    if remaining_seconds < alert_filters.min_seconds_to_market_end:
        return f"market ends too soon ({remaining_seconds:.0f}s left)"

    prices = [price for price in [market.yes_price, market.no_price] if price is not None]
    if not prices:
        return "missing market prices"

    return ""


def get_outcome_skip_reason(
    alert_side: str,
    market_price: Optional[float],
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    alert_filters: AlertFilters,
) -> str:
    if market_price is None:
        return f"{alert_side} price missing"

    if market_price < alert_filters.min_alert_price:
        return (
            f"{alert_side} price too low "
            f"({market_price:.1%}, min {alert_filters.min_alert_price:.0%})"
        )

    if market_price > alert_filters.max_alert_price:
        return (
            f"{alert_side} price too high "
            f"({market_price:.1%}, max {alert_filters.max_alert_price:.0%})"
        )

    if market_price > alert_filters.max_alert_contract_price:
        return f"{alert_side} price too high ({market_price:.1%})"

    if alert_side == "YES":
        if one_minute_signal.move_percent < alert_filters.min_one_minute_momentum:
            return f"YES skipped: 1m momentum not strong enough ({one_minute_signal.move_percent:+.3%})"

        if five_minute_signal.move_percent < alert_filters.min_five_minute_momentum:
            return f"YES skipped: 5m momentum not strong enough ({five_minute_signal.move_percent:+.3%})"

    if alert_side == "NO":
        if one_minute_signal.move_percent > -alert_filters.min_one_minute_momentum:
            return f"NO skipped: 1m momentum not negative enough ({one_minute_signal.move_percent:+.3%})"

        if five_minute_signal.move_percent > -alert_filters.min_five_minute_momentum:
            return f"NO skipped: 5m momentum not negative enough ({five_minute_signal.move_percent:+.3%})"

    return ""


def is_yes_trend(one_minute_signal: MomentumSignal, five_minute_signal: MomentumSignal) -> bool:
    return one_minute_signal.move_percent > 0 and five_minute_signal.move_percent > 0


def is_no_trend(one_minute_signal: MomentumSignal, five_minute_signal: MomentumSignal) -> bool:
    return one_minute_signal.move_percent < 0 and five_minute_signal.move_percent < 0


def is_direction_matched(
    alert_side: str,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
) -> bool:
    if alert_side == "YES":
        return is_yes_trend(one_minute_signal, five_minute_signal)

    return is_no_trend(one_minute_signal, five_minute_signal)


def is_momentum_strength_ok(
    alert_side: str,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    alert_filters: AlertFilters,
) -> bool:
    if alert_side == "YES":
        return (
            one_minute_signal.move_percent >= alert_filters.min_one_minute_momentum
            and five_minute_signal.move_percent >= alert_filters.min_five_minute_momentum
        )

    return (
        one_minute_signal.move_percent <= -alert_filters.min_one_minute_momentum
        and five_minute_signal.move_percent <= -alert_filters.min_five_minute_momentum
    )


def is_price_within_alert_range(price: float, alert_filters: AlertFilters) -> bool:
    return (
        alert_filters.min_alert_price <= price <= alert_filters.max_alert_price
        and price <= alert_filters.max_alert_contract_price
    )


def qualifies_shadow_alert(
    alert_side: str,
    market_price: Optional[float],
    ev: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    shadow_filters: ShadowFilters,
) -> bool:
    if not shadow_filters.enabled:
        return False

    if market_price is None or ev < shadow_filters.ev_threshold:
        return False

    if market_price > shadow_filters.max_contract_price:
        return False

    return is_direction_matched(alert_side, one_minute_signal, five_minute_signal)


def summarize_official_missed_rules(
    alert_side: str,
    market_price: Optional[float],
    ev: float,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    alert_filters: AlertFilters,
    alert_threshold: float,
) -> str:
    missed_rules = []

    if ev < alert_threshold:
        missed_rules.append("ev_below_alert_threshold")

    if market_price is None:
        missed_rules.append("price_missing")
    else:
        if market_price < alert_filters.min_alert_price:
            missed_rules.append("price_below_alert_min")
        if market_price > alert_filters.max_alert_price or market_price > alert_filters.max_alert_contract_price:
            missed_rules.append("price_above_alert_max")

    if not is_direction_matched(alert_side, one_minute_signal, five_minute_signal):
        missed_rules.append("direction_not_matched")
    elif not is_momentum_strength_ok(alert_side, one_minute_signal, five_minute_signal, alert_filters):
        missed_rules.append("momentum_not_strong_enough")

    return ";".join(missed_rules)


def get_outcome_skip_summary(
    market: PolymarketMarket,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
    alert_filters: AlertFilters,
) -> str:
    yes_skip_reason = get_outcome_skip_reason(
        "YES",
        market.yes_price,
        one_minute_signal,
        five_minute_signal,
        alert_filters,
    )
    no_skip_reason = get_outcome_skip_reason(
        "NO",
        market.no_price,
        one_minute_signal,
        five_minute_signal,
        alert_filters,
    )

    if yes_skip_reason and no_skip_reason:
        return f"{yes_skip_reason}; {no_skip_reason}"

    return ""


def seconds_to_market_end(market: PolymarketMarket) -> float:
    return market.end_timestamp - datetime.now().timestamp()


def seconds_after_market_start(market: PolymarketMarket) -> float:
    return datetime.now().timestamp() - market.start_timestamp


def should_alert(
    market_slug: str,
    outcome: str,
    ev: float,
    threshold: float,
    cooldown_seconds: int,
    last_alert_times: dict,
) -> bool:
    if ev < threshold:
        return False

    alert_key = (market_slug, outcome)
    now = monotonic()
    last_alert_time = last_alert_times.get(alert_key)

    if last_alert_time is None:
        last_alert_times[alert_key] = now
        return True

    if now - last_alert_time < cooldown_seconds:
        return False

    last_alert_times[alert_key] = now
    return True


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped. No trades were placed.", flush=True)
