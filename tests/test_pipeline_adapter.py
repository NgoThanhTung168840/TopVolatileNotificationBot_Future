from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal
from types import MappingProxyType

from top_futures_notification_bot.binance_http import BatchDeadline, ContractError
from top_futures_notification_bot.book import BookGateResult, BookSnapshot
from top_futures_notification_bot.domain import ReasonCode, Result
from top_futures_notification_bot.klines import Candle
from top_futures_notification_bot.liquidity import LiquidityGateResult, Ticker24h
from top_futures_notification_bot.open_interest import OpenInterestChange
from top_futures_notification_bot.pipeline_adapter import (
    ConcretePipelineAdapter,
    CoreStage,
    PipelinePolicy,
)
from top_futures_notification_bot.premium import PremiumGateResult, PremiumSnapshot
from top_futures_notification_bot.universe import ExchangeSnapshot, SymbolSpec

from .kline_helpers import AS_OF_MS, candle_series


def spec(symbol: str) -> SymbolSpec:
    return SymbolSpec(symbol, "USDT", "PERPETUAL", "TRADING")


def book(symbol: str) -> BookSnapshot:
    return BookSnapshot(
        symbol,
        Decimal("100"),
        Decimal("100"),
        Decimal("100.01"),
        Decimal("100"),
        AS_OF_MS,
        Decimal("1"),
        Decimal("10000"),
    )


class Sources:
    def __init__(self, symbols: tuple[str, ...]) -> None:
        self.symbols = symbols
        self.stages: list[str] = []
        self.fail_kline: set[str] = set()
        self.reject_premium: set[str] = set()
        self.empty_tickers = False
        self.hourly_funding_symbols: frozenset[str] = frozenset()
        self.kline_symbols: tuple[str, ...] = ()
        self.closes: dict[str, Decimal] = {}

    def candles(self, symbol: str) -> tuple[Candle, ...]:
        series = candle_series()
        close = self.closes.get(symbol, Decimal("105"))
        last = series[-1]
        return (*series[:-1], replace(
            last, close=close, high=max(last.high, close), low=min(last.low, close)
        ))

    async def core(self, *, requested_as_of_ms: int, deadline: BatchDeadline) -> CoreStage:
        self.stages.append("core")
        exchange = ExchangeSnapshot(
            MappingProxyType({symbol: spec(symbol) for symbol in self.symbols}), 2400
        )
        tickers = LiquidityGateResult(
            MappingProxyType(
                {
                    symbol: Ticker24h(symbol, Decimal("100000000"), AS_OF_MS)
                    for symbol in (() if self.empty_tickers else self.symbols)
                }
            ),
            frozenset(),
            frozenset(),
        )
        return CoreStage(
            requested_as_of_ms, AS_OF_MS, exchange, tickers, self.hourly_funding_symbols
        )

    async def klines(self, symbols, *, as_of_ms, deadline):  # type: ignore[no-untyped-def]
        self.stages.append("klines")
        self.kline_symbols = symbols
        return {
            symbol: (
                Result.failure(ReasonCode.KLINE_REQUEST_FAILED)
                if symbol in self.fail_kline
                else Result.success(self.candles(symbol))
            )
            for symbol in symbols
        }

    async def books(self, symbols, *, reference_time_ms, deadline):  # type: ignore[no-untyped-def]
        self.stages.append("books")
        return BookGateResult(
            MappingProxyType({symbol: book(symbol) for symbol in symbols}),
            MappingProxyType({}),
            frozenset(),
        )

    async def premiums(self, symbols, *, reference_time_ms, deadline):  # type: ignore[no-untyped-def]
        self.stages.append("premiums")
        eligible = {
            symbol: PremiumSnapshot(
                symbol,
                Decimal("100"),
                Decimal("99"),
                Decimal("0.01"),
                Decimal("1"),
                AS_OF_MS,
            )
            for symbol in symbols
            if symbol not in self.reject_premium
        }
        return PremiumGateResult(
            MappingProxyType(eligible),
            MappingProxyType({symbol: ReasonCode.STALE_PREMIUM for symbol in self.reject_premium}),
        )

    async def open_interest(  # type: ignore[no-untyped-def]
        self, symbols, *, as_of_ms, reference_time_ms, deadline
    ):
        self.stages.append("oi")
        return {
            symbol: Result.success(
                OpenInterestChange(
                    symbol,
                    Decimal("100"),
                    Decimal("101"),
                    AS_OF_MS - 300_000,
                    AS_OF_MS,
                    Decimal("1"),
                )
            )
            for symbol in symbols
        }


class ConcretePipelineTests(unittest.IsolatedAsyncioTestCase):
    def adapter(self, sources: Sources) -> ConcretePipelineAdapter:
        return ConcretePipelineAdapter(
            sources=sources,
            policy=PipelinePolicy(Decimal("0"), 0, Decimal("0")),
        )

    async def test_stage_order_join_isolation_and_final_context(self) -> None:
        sources = Sources(("BTCUSDT", "ETHUSDT", "XUSDT", *(f"S{i}USDT" for i in range(9))))
        sources.fail_kline.add("XUSDT")
        sources.reject_premium.add("S8USDT")
        result = await self.adapter(sources).build(
            as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10)
        )
        self.assertEqual(sources.stages, ["core", "klines", "books", "premiums", "oi"])
        candidate_symbols = {candidate.symbol for candidate in result.candidates}
        self.assertTrue(candidate_symbols)
        self.assertFalse(candidate_symbols.intersection({"BTCUSDT", "ETHUSDT"}))
        self.assertEqual((result.kline_attempted, result.kline_successful), (10, 9))
        self.assertIsNone(result.context.btc)
        self.assertIsNone(result.context.eth)
        self.assertNotIn("XUSDT", {candidate.symbol for candidate in result.candidates})

    async def test_minimum_absolute_return_applies_to_both_directions(self) -> None:
        sources = Sources(("UPUSDT", "DOWNUSDT", "SMALLUSDT"))
        sources.closes = {"DOWNUSDT": Decimal("95"), "SMALLUSDT": Decimal("104.99")}
        result = await self.adapter(sources).build(
            as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10)
        )
        self.assertEqual(
            {candidate.symbol for candidate in result.candidates}, {"UPUSDT", "DOWNUSDT"}
        )

        quiet = Sources(("SMALLUSDT",))
        quiet.closes = {"SMALLUSDT": Decimal("104.99")}
        empty = await self.adapter(quiet).build(as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10))
        self.assertEqual(empty.candidates, ())
        self.assertEqual(quiet.stages, ["core", "klines"])

    async def test_hourly_funding_is_excluded_before_klines(self) -> None:
        sources = Sources(("HOURUSDT", "OTHERUSDT"))
        sources.hourly_funding_symbols = frozenset({"HOURUSDT"})
        result = await self.adapter(sources).build(
            as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10)
        )
        self.assertEqual(sources.kline_symbols, ("OTHERUSDT",))
        self.assertEqual(result.kline_attempted, 1)
        self.assertEqual([candidate.symbol for candidate in result.candidates], ["OTHERUSDT"])

    async def test_coverage_gate_stops_before_book_at_89_and_continues_at_90(self) -> None:
        symbols = tuple(f"S{i}USDT" for i in range(10))
        failing = Sources(symbols)
        failing.fail_kline.update(symbols[:2])
        with self.assertRaises(ContractError):
            await self.adapter(failing).build(as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10))
        self.assertEqual(failing.stages, ["core", "klines"])
        passing = Sources(symbols)
        passing.fail_kline.add(symbols[0])
        await self.adapter(passing).build(as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10))
        self.assertIn("books", passing.stages)

    async def test_preliminary_enrichment_is_capped_at_twenty(self) -> None:
        sources = Sources(tuple(f"S{i:02d}USDT" for i in range(25)))
        result = await self.adapter(sources).build(
            as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10)
        )
        self.assertLessEqual(len(result.candidates), 3)

    async def test_empty_ticker_universe_is_valid_and_join_bypass_is_rejected(self) -> None:
        empty = Sources(())
        result = await self.adapter(empty).build(
            as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10)
        )
        self.assertEqual(
            (result.universe_count, result.kline_attempted, result.kline_successful), (0, 0, 0)
        )
        self.assertEqual(empty.stages, ["core"])

        filtered = Sources(("BTCUSDT", "ETHUSDT"))
        filtered.empty_tickers = True
        filtered_result = await self.adapter(filtered).build(
            as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10)
        )
        self.assertEqual(filtered_result.universe_count, 2)
        self.assertEqual(filtered.stages, ["core"])

        bad = Sources(("BTCUSDT",))
        original = bad.core

        async def broken(*, requested_as_of_ms: int, deadline: BatchDeadline) -> CoreStage:
            core = await original(requested_as_of_ms=requested_as_of_ms, deadline=deadline)
            ticker = Ticker24h("EVILUSDT", Decimal("1"), AS_OF_MS)
            return CoreStage(
                core.as_of_ms,
                core.reference_time_ms,
                core.exchange,
                LiquidityGateResult(
                    MappingProxyType({"EVILUSDT": ticker}), frozenset(), frozenset()
                ),
            )

        bad.core = broken  # type: ignore[method-assign]
        with self.assertRaises(ContractError):
            await self.adapter(bad).build(as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(10))
