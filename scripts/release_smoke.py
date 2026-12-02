"""Read-only release smoke: fixtures by default, hardened public Binance live calls."""

from __future__ import annotations

import argparse
import json
import time
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from top_futures_notification_bot.liquidity import parse_and_filter_tickers
from top_futures_notification_bot.time_window import parse_server_time
from top_futures_notification_bot.universe import parse_exchange_info

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://fapi.binance.com"
EXPECTED_ORIGIN = ("https", "fapi.binance.com", 443)
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
WHOLE_SMOKE_SECONDS = 20.0


def _fetch(client: httpx.Client, path: str, deadline: float) -> Any:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError("live smoke deadline exhausted")
    with client.stream("GET", path, timeout=min(10.0, remaining)) as response:
        _validate_response(response, path)
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                declared_size = int(content_length)
            except ValueError as exc:
                raise RuntimeError("live smoke Content-Length is invalid") from exc
            if declared_size < 0 or declared_size > MAX_RESPONSE_BYTES:
                raise RuntimeError("live smoke response exceeds size limit")
        payload = bytearray()
        for chunk in response.iter_bytes():
            if time.monotonic() > deadline:
                raise RuntimeError("live smoke response arrived after deadline")
            if len(payload) + len(chunk) > MAX_RESPONSE_BYTES:
                raise RuntimeError("live smoke response exceeds size limit")
            payload.extend(chunk)
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError("live smoke response contains invalid JSON") from exc


def _validate_response(response: httpx.Response, path: str) -> None:
    parsed = urlsplit(str(response.url))
    origin = (parsed.scheme, parsed.hostname, parsed.port or 443)
    if origin != EXPECTED_ORIGIN or parsed.path != path or parsed.query or parsed.fragment:
        raise RuntimeError("live smoke response origin/path mismatch")
    if response.status_code != 200:
        raise RuntimeError(f"live smoke HTTP status {response.status_code}")
    if "application/json" not in response.headers.get("content-type", "").lower():
        raise RuntimeError("live smoke response is not JSON")


def _live_payloads() -> tuple[Any, Any, Any]:
    deadline = time.monotonic() + WHOLE_SMOKE_SECONDS
    with httpx.Client(
        base_url=BASE,
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": "TopFuturesNotificationBot-smoke"},
    ) as client:
        time_payload = _fetch(client, "/fapi/v1/time", deadline)
        parse_server_time(time_payload)
        exchange_payload = _fetch(client, "/fapi/v1/exchangeInfo", deadline)
        exchange = parse_exchange_info(exchange_payload)
        ticker_payload = _fetch(client, "/fapi/v1/ticker/24hr", deadline)
        parse_and_filter_tickers(
            ticker_payload, universe=exchange.symbols, minimum_quote_volume=Decimal("0")
        )
    return time_payload, exchange_payload, ticker_payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if args.live:
        time_payload, exchange_payload, ticker_payload = _live_payloads()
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
        ticker_payload, universe=exchange.symbols, minimum_quote_volume=Decimal("0")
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
