from dataclasses import dataclass

import requests

from strategies.ev import EvResult
from strategies.momentum import MomentumSignal
from utils.polymarket import PolymarketMarket


@dataclass
class TelegramNotifier:
    enabled: bool
    bot_token: str
    chat_id: str
    timeout_seconds: int = 10

    def is_configured(self) -> bool:
        return self.enabled and bool(self.bot_token) and bool(self.chat_id)

    def send_alert(
        self,
        *,
        strategy_version: str,
        market: PolymarketMarket,
        alert_side: str,
        ev_result: EvResult,
        one_minute_signal: MomentumSignal,
        five_minute_signal: MomentumSignal,
    ) -> None:
        if not self.is_configured():
            return

        text = build_alert_message(
            strategy_version=strategy_version,
            market=market,
            alert_side=alert_side,
            ev_result=ev_result,
            one_minute_signal=one_minute_signal,
            five_minute_signal=five_minute_signal,
        )
        self.send_text(text)

    def send_text(self, text: str) -> bool:
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as error:
            print(f"Telegram alert failed: {error.__class__.__name__}", flush=True)
            return False

        if response.status_code >= 400:
            print(
                f"Telegram alert failed: HTTP {response.status_code} {response.text[:200]}",
                flush=True,
            )
            return False

        return True


def build_alert_message(
    *,
    strategy_version: str,
    market: PolymarketMarket,
    alert_side: str,
    ev_result: EvResult,
    one_minute_signal: MomentumSignal,
    five_minute_signal: MomentumSignal,
) -> str:
    return "\n".join(
        [
            f"EV ALERT: {alert_side}",
            f"Strategy: {strategy_version}",
            f"Market: {market.question}",
            f"Slug: {market.slug}",
            f"Market price: {format_percent(ev_result.market_price)}",
            f"Model probability: {format_percent(ev_result.model_probability)}",
            f"Estimated EV: {format_percent(ev_result.ev)}",
            f"BTC 1m: {format_percent(one_minute_signal.move_percent, signed=True)}",
            f"BTC 5m: {format_percent(five_minute_signal.move_percent, signed=True)}",
            f"Time left: {seconds_to_end(market):.0f}s",
            "",
            "Signal only. No trade was placed.",
        ]
    )


def format_percent(value: float, signed: bool = False) -> str:
    sign = "+" if signed else ""
    return f"{value:{sign}.1%}"


def seconds_to_end(market: PolymarketMarket) -> float:
    # Imported locally to keep this module independent from main.py helpers.
    from datetime import datetime

    return market.end_timestamp - datetime.now().timestamp()
