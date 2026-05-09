from collections import deque
from dataclasses import dataclass
from time import time
from typing import Optional


@dataclass
class MomentumSignal:
    first_price: float
    latest_price: float
    move_percent: float
    yes_probability: float


class PriceWindow:
    def __init__(self, window_seconds: int):
        self.window_seconds = window_seconds
        self.prices = deque()

    def add_price(self, price: float) -> None:
        now = time()
        self.prices.append((now, price))

        while self.prices and now - self.prices[0][0] > self.window_seconds:
            self.prices.popleft()

    def signal(self) -> Optional[MomentumSignal]:
        if len(self.prices) < 2:
            return None

        first_price = self.prices[0][1]
        latest_price = self.prices[-1][1]
        move_percent = (latest_price - first_price) / first_price

        return MomentumSignal(
            first_price=first_price,
            latest_price=latest_price,
            move_percent=move_percent,
            yes_probability=estimate_yes_probability(move_percent),
        )


def estimate_yes_probability(move_percent: float) -> float:
    """Convert short-term BTC momentum into a simple probability estimate.

    This is intentionally basic. A 0.20% move over the window shifts the model
    from 50% toward about 60%. The clamp keeps the first model conservative.
    """
    probability = 0.50 + (move_percent * 50)
    return clamp(probability, 0.35, 0.65)


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
