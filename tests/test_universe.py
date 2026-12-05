from __future__ import annotations

import unittest
from decimal import Decimal

from top_futures_notification_bot.binance_http import ContractError
from top_futures_notification_bot.liquidity import parse_and_filter_tickers
from top_futures_notification_bot.universe import (
    ExchangeInfoCache,
    ExchangeSnapshot,
    parse_exchange_info,
)

from .helpers import load_json


class MutableClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class UniverseTests(unittest.IsolatedAsyncioTestCase):
    def test_d2_uni_01_filters_exact_scope(self) -> None:
        snapshot = parse_exchange_info(load_json("binance/exchange_info/success.json"))
        self.assertEqual(set(snapshot.symbols), {"BTCUSDT", "ETHUSDT"})
        self.assertEqual(snapshot.request_weight_limit, 2400)
        with self.assertRaises(TypeError):
            snapshot.symbols["X"] = snapshot.symbols["BTCUSDT"]  # type: ignore[index]

    def test_unsupported_unicode_symbol_is_ignored_without_hiding_valid_scope(self) -> None:
        payload = load_json("binance/exchange_info/success.json")
        payload["symbols"].append(
            {
                **payload["symbols"][0],
                "symbol": "币安人生USDT",
            }
        )
        snapshot = parse_exchange_info(payload)
        self.assertEqual(set(snapshot.symbols), {"BTCUSDT", "ETHUSDT"})

    def test_contract_errors_for_missing_fields_and_empty_universe(self) -> None:
        payloads: tuple[object, ...] = (
            {},
            {"symbols": [], "rateLimits": []},
            {
                "symbols": [{"symbol": "BTCUSDT"}],
                "rateLimits": [
                    {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "limit": 2400}
                ],
            },
        )
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaises(ContractError):
                parse_exchange_info(payload)

    def test_exchange_info_rejects_bad_limits_duplicates_and_records(self) -> None:
        base = load_json("binance/exchange_info/success.json")
        variants = [
            [],
            {"symbols": [1], "rateLimits": base["rateLimits"]},
            {"symbols": base["symbols"], "rateLimits": [1]},
            {
                "symbols": [base["symbols"][0], base["symbols"][0]],
                "rateLimits": base["rateLimits"],
            },
            {
                "symbols": base["symbols"],
                "rateLimits": [
                    {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "limit": 0}
                ],
            },
            {
                "symbols": base["symbols"],
                "rateLimits": [
                    {
                        "rateLimitType": "REQUEST_WEIGHT",
                        "interval": "MINUTE",
                        "intervalNum": 2,
                        "limit": 2400,
                    }
                ],
            },
            {
                "symbols": base["symbols"],
                "rateLimits": base["rateLimits"] + base["rateLimits"],
            },
            {
                "symbols": [
                    {
                        **base["symbols"][0],
                        "symbol": "btc/usdt",
                    }
                ],
                "rateLimits": base["rateLimits"],
            },
        ]
        for payload in variants:
            with self.subTest(payload=payload), self.assertRaises(ContractError):
                parse_exchange_info(payload)

    async def test_d2_uni_02_cache_hit_expire_and_refresh_failure(self) -> None:
        clock = MutableClock()
        cache = ExchangeInfoCache(ttl_seconds=10, monotonic=clock)
        snapshot = parse_exchange_info(load_json("binance/exchange_info/success.json"))
        calls = 0

        async def load_success() -> ExchangeSnapshot:
            nonlocal calls
            calls += 1
            return snapshot

        self.assertIs(await cache.get(load_success), snapshot)
        self.assertIs(await cache.get(load_success), snapshot)
        self.assertEqual(calls, 1)
        clock.now += 11

        async def load_failure() -> ExchangeSnapshot:
            raise RuntimeError("refresh failed")

        with self.assertRaises(RuntimeError):
            await cache.get(load_failure)

    def test_d2_liq_01_ticker_boundary(self) -> None:
        snapshot = parse_exchange_info(load_json("binance/exchange_info/success.json"))
        result = parse_and_filter_tickers(
            load_json("binance/ticker_24h/success.json"),
            universe=snapshot.symbols,
            minimum_quote_volume=Decimal("20000000"),
        )
        self.assertEqual(set(result.eligible), {"BTCUSDT"})
        self.assertEqual(result.below_minimum, frozenset({"ETHUSDT"}))
        self.assertEqual(result.missing, frozenset())
        with self.assertRaises(TypeError):
            result.eligible["ETHUSDT"] = result.eligible["BTCUSDT"]  # type: ignore[index]

        only_btc = parse_and_filter_tickers(
            [load_json("binance/ticker_24h/success.json")[0]],
            universe=snapshot.symbols,
            minimum_quote_volume=Decimal("20000000"),
        )
        self.assertEqual(only_btc.missing, frozenset({"ETHUSDT"}))
        self.assertEqual(only_btc.below_minimum, frozenset())

    def test_ticker_contract_failure(self) -> None:
        snapshot = parse_exchange_info(load_json("binance/exchange_info/success.json"))
        with self.assertRaises(ContractError):
            parse_and_filter_tickers(
                [{"symbol": "BTCUSDT", "quoteVolume": "bad", "closeTime": 1_796_259_910_000}],
                universe=snapshot.symbols,
                minimum_quote_volume=Decimal("20000000"),
            )

        invalid_payloads: tuple[object, ...] = (
            {},
            [1],
            [{"quoteVolume": "1", "closeTime": 1_796_259_910_000}],
            [{"symbol": "USDCUSDT", "quoteVolume": "1", "closeTime": 1_796_259_910_000}],
            [
                {"symbol": "BTCUSDT", "quoteVolume": "1", "closeTime": 1_796_259_910_000},
                {"symbol": "BTCUSDT", "quoteVolume": "1", "closeTime": 1_796_259_910_000},
            ],
            [{"symbol": "BTCUSDT", "quoteVolume": "-1", "closeTime": 1_796_259_910_000}],
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ContractError):
                parse_and_filter_tickers(
                    payload,
                    universe=snapshot.symbols,
                    minimum_quote_volume=Decimal("0"),
                )
        with self.assertRaises(ValueError):
            parse_and_filter_tickers(
                [], universe=snapshot.symbols, minimum_quote_volume=Decimal("-1")
            )

    def test_cache_rejects_non_positive_ttl(self) -> None:
        with self.assertRaises(ValueError):
            ExchangeInfoCache(ttl_seconds=0, monotonic=MutableClock())
