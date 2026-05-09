import os
from dataclasses import dataclass
from typing import List

from dotenv import load_dotenv


@dataclass
class Settings:
    binance_ws_url: str
    binance_rest_price_url: str
    gamma_api_base: str
    clob_api_base: str
    strategy_version: str
    ev_alert_threshold: float
    polymarket_refresh_seconds: int
    momentum_window_seconds: int
    five_minute_momentum_window_seconds: int
    min_one_minute_momentum: float
    min_five_minute_momentum: float
    max_alert_contract_price: float
    rest_price_poll_seconds: int
    rest_price_retry_seconds: int
    alert_cooldown_seconds: int
    alert_log_path: str
    shadow_alert_log_path: str
    log_shadow_alerts: bool
    shadow_ev_alert_threshold: float
    shadow_max_alert_contract_price: float
    shadow_alert_cooldown_seconds: int
    candidate_alert_log_path: str
    log_candidate_alerts: bool
    candidate_ev_threshold: float
    candidate_min_contract_price: float
    candidate_max_contract_price: float
    candidate_alert_cooldown_seconds: int
    scan_log_path: str
    log_scans: bool
    scan_log_every_seconds: int
    fillability_log_path: str
    log_fillability_checks: bool
    fillability_check_delays_seconds: List[int]
    min_seconds_after_market_start: int
    min_seconds_to_market_end: int
    min_alert_price: float
    max_alert_price: float
    telegram_alerts_enabled: bool
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_timeout_seconds: int


def load_settings() -> Settings:
    load_dotenv()

    return Settings(
        binance_ws_url=os.getenv(
            "BINANCE_WS_URL",
            "wss://stream.binance.com:9443/ws/btcusdt@trade",
        ),
        binance_rest_price_url=os.getenv(
            "BINANCE_REST_PRICE_URL",
            "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
        ),
        gamma_api_base=os.getenv(
            "GAMMA_API_BASE",
            "https://gamma-api.polymarket.com",
        ),
        clob_api_base=os.getenv(
            "CLOB_API_BASE",
            "https://clob.polymarket.com",
        ),
        strategy_version=os.getenv("STRATEGY_VERSION", "strict_ev15_momentum_v1"),
        ev_alert_threshold=float(os.getenv("EV_ALERT_THRESHOLD", "0.15")),
        polymarket_refresh_seconds=int(os.getenv("POLYMARKET_REFRESH_SECONDS", "15")),
        momentum_window_seconds=int(os.getenv("MOMENTUM_WINDOW_SECONDS", "60")),
        five_minute_momentum_window_seconds=int(os.getenv("FIVE_MINUTE_MOMENTUM_WINDOW_SECONDS", "300")),
        min_one_minute_momentum=float(os.getenv("MIN_ONE_MINUTE_MOMENTUM", "0.0003")),
        min_five_minute_momentum=float(os.getenv("MIN_FIVE_MINUTE_MOMENTUM", "0.0003")),
        max_alert_contract_price=float(os.getenv("MAX_ALERT_CONTRACT_PRICE", "0.50")),
        rest_price_poll_seconds=int(os.getenv("REST_PRICE_POLL_SECONDS", "2")),
        rest_price_retry_seconds=int(os.getenv("REST_PRICE_RETRY_SECONDS", "5")),
        alert_cooldown_seconds=int(os.getenv("ALERT_COOLDOWN_SECONDS", "60")),
        alert_log_path=os.getenv("ALERT_LOG_PATH", "logs/alerts.csv"),
        shadow_alert_log_path=os.getenv("SHADOW_ALERT_LOG_PATH", "logs/shadow_alerts.csv"),
        log_shadow_alerts=os.getenv("LOG_SHADOW_ALERTS", "true").lower() == "true",
        shadow_ev_alert_threshold=float(os.getenv("SHADOW_EV_ALERT_THRESHOLD", "0.05")),
        shadow_max_alert_contract_price=float(os.getenv("SHADOW_MAX_ALERT_CONTRACT_PRICE", "0.65")),
        shadow_alert_cooldown_seconds=int(os.getenv("SHADOW_ALERT_COOLDOWN_SECONDS", "60")),
        candidate_alert_log_path=os.getenv("CANDIDATE_ALERT_LOG_PATH", "logs/candidate_alerts.csv"),
        log_candidate_alerts=os.getenv("LOG_CANDIDATE_ALERTS", "true").lower() == "true",
        candidate_ev_threshold=float(os.getenv("CANDIDATE_EV_THRESHOLD", "0.10")),
        candidate_min_contract_price=float(os.getenv("CANDIDATE_MIN_CONTRACT_PRICE", "0.30")),
        candidate_max_contract_price=float(os.getenv("CANDIDATE_MAX_CONTRACT_PRICE", "0.60")),
        candidate_alert_cooldown_seconds=int(os.getenv("CANDIDATE_ALERT_COOLDOWN_SECONDS", "60")),
        scan_log_path=os.getenv("SCAN_LOG_PATH", "logs/scans.csv"),
        log_scans=os.getenv("LOG_SCANS", "false").lower() == "true",
        scan_log_every_seconds=int(os.getenv("SCAN_LOG_EVERY_SECONDS", "15")),
        fillability_log_path=os.getenv("FILLABILITY_LOG_PATH", "logs/fillability_checks.csv"),
        log_fillability_checks=os.getenv("LOG_FILLABILITY_CHECKS", "true").lower() == "true",
        fillability_check_delays_seconds=parse_int_list(
            os.getenv("FILLABILITY_CHECK_DELAYS_SECONDS", "5,10")
        ),
        min_seconds_after_market_start=int(os.getenv("MIN_SECONDS_AFTER_MARKET_START", "30")),
        min_seconds_to_market_end=int(os.getenv("MIN_SECONDS_TO_MARKET_END", "60")),
        min_alert_price=float(os.getenv("MIN_ALERT_PRICE", "0.30")),
        max_alert_price=float(os.getenv("MAX_ALERT_PRICE", "0.50")),
        telegram_alerts_enabled=os.getenv("TELEGRAM_ALERTS_ENABLED", "false").lower() == "true",
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
        telegram_timeout_seconds=int(os.getenv("TELEGRAM_TIMEOUT_SECONDS", "10")),
    )


def parse_int_list(value: str) -> List[int]:
    return [int(item.strip()) for item in value.split(",") if item.strip()]
