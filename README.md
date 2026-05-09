# EV Bot MVP

This is a beginner-friendly, signal-only EV bot for Polymarket Bitcoin 5-minute markets.

It does **not** place trades. It only prints console alerts when the estimated edge is large enough.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python main.py
```

## What The Bot Does

1. Reads live BTC trades from Binance.
2. Tracks short-term price momentum.
3. Converts that momentum into a simple probability estimate.
4. Fetches the current Polymarket Bitcoin 5-minute market.
5. Compares model probability with market price.
6. Prints an explanation when EV is high enough.
7. Saves alerts to `logs/alerts.csv`.

## Reading An Alert

An alert shows:

- the market question
- the recent BTC move
- the model probability
- the Polymarket price
- the estimated EV

The simple formula is:

```text
EV = model probability - market price
```

Example:

```text
Model probability: 49.0%
Market price:       38.5%
Estimated EV:       10.5%
```

This means the bot thinks the contract is priced 10.5 percentage points below
its simple model estimate.

By default, the bot only alerts when:

```text
model probability - market price >= 15%
```

## Reviewing Logs

The main review file is:

```text
logs/alerts.csv
```

This file only records actual alerts. It is the best place to review win rate.

Columns include:

```text
timestamp
strategy_version
market_slug
market_question
alert_side
btc_price
market_price
model_probability
estimated_ev
seconds_after_market_start
seconds_to_market_end
one_minute_momentum
five_minute_momentum
final_outcome
result
```

The `result` column starts empty. Later, you can fill it with `win` or `loss`
after the market settles.

You can also fill results automatically:

```bash
python analyze_alerts.py
```

The script checks `logs/alerts.csv`, `logs/shadow_alerts.csv`, and
`logs/candidate_alerts.csv`, waits until a market has been closed for at least 2
minutes, then queries Polymarket Gamma API and fills:

```text
final_outcome
result
```

It creates a timestamped backup before modifying a CSV.

It also prints a report with:

```text
event-level stats
market-level first-signal stats
unified three-tier stats
strategy-version stats
side breakdown
market-price buckets
estimated-EV buckets
time-window buckets
duplicate/conflict markets
```

`strategy_version` is written into new rows so later reviews can separate rule
changes. The default is:

```text
STRATEGY_VERSION=strict_ev15_momentum_v1
```

## Shadow Alerts

Shadow alerts are looser research candidates. They do not print EV alerts.

They only record extra candidates that did not enter `logs/alerts.csv`, so the
same signal is not duplicated across both files.

They are saved here:

```text
logs/shadow_alerts.csv
```

The default shadow rules are:

```text
SHADOW_EV_ALERT_THRESHOLD=0.05
SHADOW_MAX_ALERT_CONTRACT_PRICE=0.65
```

Use this file to study how many extra candidates appear if the strategy is
slightly relaxed.

Candidate alerts are near-miss research rows. They do not print EV alerts, and
they only record rows that did not enter official or shadow alerts.

They are saved here:

```text
logs/candidate_alerts.csv
```

The default candidate rules are:

```text
CANDIDATE_EV_THRESHOLD=0.10
CANDIDATE_MIN_CONTRACT_PRICE=0.30
CANDIDATE_MAX_CONTRACT_PRICE=0.60
```

For review, treat the complete candidate set as:

```text
logs/alerts.csv + logs/shadow_alerts.csv + logs/candidate_alerts.csv
```

Optional scan logs can be enabled in `.env`:

```text
LOG_SCANS=true
SCAN_LOG_PATH=logs/scans.csv
SCAN_LOG_EVERY_SECONDS=15
```

Scan logs are for debugging, not for normal win-rate review.

## Fillability Checks

Fillability checks are live execution-quality checks. They do not place orders.

When an official alert is printed, the bot schedules order book checks after:

```text
FILLABILITY_CHECK_DELAYS_SECONDS=5,10
```

The checks are saved here:

```text
logs/fillability_checks.csv
```

The important columns are:

```text
checked_best_ask
best_ask_ev
best_ask_still_actionable
```

Use this file to verify whether the alert price was still realistically buyable
after a short manual reaction delay.

After checks accumulate, summarize them with:

```bash
python analyze_fillability.py
```

## Telegram Alerts

Telegram push is optional and disabled by default. It only sends official EV
alerts; it does not place orders.

Add these values to `.env` when you want to enable it:

```text
TELEGRAM_ALERTS_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
TELEGRAM_TIMEOUT_SECONDS=10
```

Test the connection before running the bot:

```bash
python send_telegram_test.py
```

Only `logs/alerts.csv` events are pushed. `shadow_alerts.csv` and
`candidate_alerts.csv` remain research logs and do not trigger Telegram
messages.

## False Alert Filters

The bot skips alerts when:

- the market just started
- the market is too close to ending
- the alert side is priced outside the allowed range
- the contract for that side is above 50%
- 1m and 5m BTC momentum do not agree with the alert direction

The defaults are:

```text
EV_ALERT_THRESHOLD=0.15
MIN_SECONDS_AFTER_MARKET_START=30
MIN_SECONDS_TO_MARKET_END=60
MIN_ALERT_PRICE=0.30
MAX_ALERT_PRICE=0.50
MAX_ALERT_CONTRACT_PRICE=0.50
MIN_ONE_MINUTE_MOMENTUM=0.0003
MIN_FIVE_MINUTE_MOMENTUM=0.0003
```

When a signal is skipped, the reason is saved in the `skip_reason` column.

## Important

This first version is for learning and experimentation only. It is not financial advice, and it should not be connected to automatic trading.
