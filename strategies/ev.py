from dataclasses import dataclass


@dataclass
class EvResult:
    outcome: str
    model_probability: float
    market_price: float
    ev: float


def calculate_ev(outcome: str, model_probability: float, market_price: float) -> EvResult:
    """Expected value for a $1 payout binary share.

    If YES costs 0.47 and your model says YES is 0.55 likely:
    EV = 0.55 - 0.47 = 0.08
    """
    return EvResult(
        outcome=outcome,
        model_probability=model_probability,
        market_price=market_price,
        ev=model_probability - market_price,
    )
