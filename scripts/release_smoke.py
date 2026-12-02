"""Read-only release smoke: fixture by default, optional public Binance live calls."""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

from top_futures_notification_bot.liquidity import parse_and_filter_tickers
from top_futures_notification_bot.time_window import parse_server_time
from top_futures_notification_bot.universe import parse_exchange_info

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://fapi.binance.com"


def fetch(path: str):  # type: ignore[no-untyped-def]
    request = urllib.request.Request(
        BASE + path, headers={"User-Agent": "TopFuturesNotificationBot-smoke"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if args.live:
        time_payload = fetch("/fapi/v1/time")
        exchange_payload = fetch("/fapi/v1/exchangeInfo")
        ticker_payload = fetch("/fapi/v1/ticker/24hr")
        mode = "live"
    else:
        time_payload = json.loads((ROOT / "tests/fixtures/binance/time/success.json").read_text())
        exchange_payload = json.loads(
            (ROOT / "tests/fixtures/binance/exchange_info/success.json").read_text()
        )
        ticker_payload = json.loads(
            (ROOT / "tests/fixtures/binance/ticker_24h/success.json").read_text()
        )
        mode = "fixture"
    server_time = parse_server_time(time_payload)
    exchange = parse_exchange_info(exchange_payload)
    liquidity = parse_and_filter_tickers(
        ticker_payload, universe=exchange.symbols, minimum_quote_volume=0
    )
    print(
        json.dumps(
            {
                "mode": mode,
                "server_time_valid": server_time > 0,
                "universe_count": len(exchange.symbols),
                "ticker_mapped": len(liquidity.eligible),
                "scope": "USDT_PERPETUAL_TRADING",
                "account_or_order_calls": 0,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
