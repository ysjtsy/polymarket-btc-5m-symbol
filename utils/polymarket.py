import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests


@dataclass
class PolymarketMarket:
    question: str
    slug: str
    yes_token_id: str
    no_token_id: str
    yes_price: Optional[float]
    no_price: Optional[float]
    start_timestamp: int
    end_timestamp: int


@dataclass
class OrderBookSnapshot:
    best_bid: Optional[float]
    best_bid_size: Optional[float]
    best_ask: Optional[float]
    best_ask_size: Optional[float]
    midpoint: Optional[float]


class PolymarketClient:
    def __init__(self, gamma_api_base: str, clob_api_base: str):
        self.gamma_api_base = gamma_api_base.rstrip("/")
        self.clob_api_base = clob_api_base.rstrip("/")

    def get_current_btc_5m_market(self) -> Optional[PolymarketMarket]:
        """Find the current Bitcoin Up or Down 5-minute market.

        Polymarket 5-minute market slugs use the round start timestamp, for example:
        btc-updown-5m-1772040000
        """
        now = int(datetime.now(timezone.utc).timestamp())

        for start_timestamp in candidate_round_start_timestamps():
            if not is_active_round(start_timestamp, now):
                continue

            market = self.get_btc_5m_market_by_start_timestamp(start_timestamp)
            if market:
                return market

        return None

    def get_btc_5m_market_by_start_timestamp(
        self,
        start_timestamp: int,
    ) -> Optional[PolymarketMarket]:
        slug = f"btc-updown-5m-{start_timestamp}"
        response = requests.get(
            f"{self.gamma_api_base}/events",
            params={"slug": slug},
            timeout=10,
        )
        response.raise_for_status()

        events = response.json()
        if not events:
            return None

        market_data = first_market(events[0])
        if not market_data:
            return None

        outcomes = parse_json_field(market_data.get("outcomes"))
        token_ids = parse_json_field(market_data.get("clobTokenIds"))

        yes_index = find_outcome_index(outcomes, "Up")
        no_index = find_outcome_index(outcomes, "Down")
        if yes_index is None or no_index is None:
            yes_index = find_outcome_index(outcomes, "Yes")
            no_index = find_outcome_index(outcomes, "No")

        if yes_index is None or no_index is None:
            return None

        yes_token_id = str(token_ids[yes_index])
        no_token_id = str(token_ids[no_index])

        return PolymarketMarket(
            question=market_data.get("question", events[0].get("title", slug)),
            slug=slug,
            yes_token_id=yes_token_id,
            no_token_id=no_token_id,
            yes_price=self.get_mid_price(yes_token_id),
            no_price=self.get_mid_price(no_token_id),
            start_timestamp=start_timestamp,
            end_timestamp=start_timestamp + 300,
        )

    def get_mid_price(self, token_id: str) -> Optional[float]:
        response = requests.get(
            f"{self.clob_api_base}/midpoint",
            params={"token_id": token_id},
            timeout=10,
        )

        if response.status_code == 404:
            return None

        response.raise_for_status()
        data = response.json()
        midpoint = data.get("mid")
        if midpoint is None:
            return None

        return float(midpoint)

    def get_order_book_snapshot(self, token_id: str) -> OrderBookSnapshot:
        response = requests.get(
            f"{self.clob_api_base}/book",
            params={"token_id": token_id},
            timeout=10,
        )

        if response.status_code == 404:
            return OrderBookSnapshot(None, None, None, None, None)

        response.raise_for_status()
        data = response.json()
        bid = best_price_level(data.get("bids", []), max)
        ask = best_price_level(data.get("asks", []), min)
        best_bid = bid[0] if bid else None
        best_ask = ask[0] if ask else None
        midpoint = None
        if best_bid is not None and best_ask is not None:
            midpoint = (best_bid + best_ask) / 2

        return OrderBookSnapshot(
            best_bid=best_bid,
            best_bid_size=bid[1] if bid else None,
            best_ask=best_ask,
            best_ask_size=ask[1] if ask else None,
            midpoint=midpoint,
        )


def candidate_round_start_timestamps() -> List[int]:
    now = int(datetime.now(timezone.utc).timestamp())

    # Polymarket 5-minute round slugs are based on the round start time.
    current_start = (now // 300) * 300

    # Check the active round first. Include nearby rounds only for clock wiggle.
    return [current_start, current_start - 300, current_start + 300]


def is_active_round(start_timestamp: int, now: int) -> bool:
    return start_timestamp <= now < start_timestamp + 300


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


def best_price_level(levels: List[Dict[str, Any]], price_func) -> Optional[tuple]:
    parsed_levels = [
        (float(level["price"]), float(level["size"]))
        for level in levels
        if float(level["size"]) > 0
    ]
    if not parsed_levels:
        return None

    best_price = price_func(price for price, _ in parsed_levels)
    for price, size in parsed_levels:
        if price == best_price:
            return price, size

    return None
