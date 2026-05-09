# EV Bot Project Context

## Project Goal

Build a beginner-friendly EV (Expected Value) trading bot for Polymarket Bitcoin 5-minute markets.

Phase 1 is signal-only:
- no automatic trading
- no private keys
- no order placement
- console alerts only

Core idea:
"Do not predict direction. Predict pricing errors."

## MVP Flow

1. Read live BTC price from Binance.
2. Track short-term momentum.
3. Estimate a simple YES probability.
4. Fetch the current Polymarket Bitcoin 5-minute market.
5. Compare model probability with market price.
6. Print an alert only when EV is above the configured threshold.

## Coding Style

Keep code clear, small, and readable. Prefer simple functions and practical comments over clever abstractions.
