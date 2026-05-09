import json
from asyncio import sleep

import requests
import websockets


async def btc_trade_prices(
    ws_url: str,
    rest_price_url: str,
    rest_poll_seconds: int,
    rest_retry_seconds: int,
):
    """Yield live BTCUSDT trade prices from Binance."""
    try:
        async with websockets.connect(
            ws_url,
            open_timeout=5,
            ping_interval=20,
            ping_timeout=20,
            proxy=None,
        ) as websocket:
            async for message in websocket:
                data = json.loads(message)
                yield float(data["p"])
    except Exception as error:
        print(f"Binance websocket failed: {error}", flush=True)
        print("Falling back to Binance REST price polling.\n", flush=True)

        while True:
            try:
                yield get_rest_price(rest_price_url)
            except requests.RequestException as rest_error:
                print(
                    f"Binance REST price failed: {rest_error}. "
                    f"Retrying in {rest_retry_seconds}s.",
                    flush=True,
                )
                await sleep(rest_retry_seconds)
                continue

            await sleep(rest_poll_seconds)


def get_rest_price(rest_price_url: str) -> float:
    try:
        response = requests.get(rest_price_url, timeout=10)
        response.raise_for_status()
        return float(response.json()["price"])
    except requests.exceptions.ProxyError:
        # If the system proxy is unhealthy, try one direct request before giving up.
        session = requests.Session()
        session.trust_env = False
        response = session.get(rest_price_url, timeout=10)
        response.raise_for_status()
        return float(response.json()["price"])
