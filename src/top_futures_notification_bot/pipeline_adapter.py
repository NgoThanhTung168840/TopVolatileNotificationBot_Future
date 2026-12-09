"""Concrete domain pipeline wiring acquisition stages to deterministic scoring."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from .binance_core import fetch_batch_window
from .binance_http import BatchDeadline, BinanceHttpClient, ContractError
from .book import BookGateResult, parse_and_gate_books
from .candle_metrics import CandleMetrics, MetricError, calculate_candle_metrics, liquidity_gate
from .config import Settings
from .domain import Result
from .klines import Candle, KlineCollector
from .liquidity import LiquidityGateResult, parse_and_filter_tickers
from .open_interest import OpenInterestChange, collect_open_interest_changes
from .orchestration import PipelineSnapshot
from .premium import PremiumGateResult, parse_and_gate_premiums, parse_funding_intervals
from .scoring import assemble_enriched_candidates, rank_final_candidates, score_enriched_candidates
from .selection import UniverseCandidate, build_market_context, score_universe, select_preliminary
from .time_window import parse_server_time
from .universe import ExchangeInfoCache, ExchangeSnapshot, parse_exchange_info
from .weight import RequestWeightGovernor


@dataclass(frozen=True, slots=True)
class CoreStage:
    as_of_ms: int
    reference_time_ms: int
    exchange: ExchangeSnapshot
    tickers: LiquidityGateResult
    hourly_funding_symbols: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class PipelinePolicy:
    minimum_volume_5m: Decimal
    minimum_trade_count_5m: int
    minimum_opportunity_score: Decimal
    top_n: int = 3
    preliminary_composite_count: int = 15
    preliminary_swing_count: int = 5
    minimum_kline_coverage: Decimal = Decimal("0.90")


class PipelineSources(Protocol):
    async def core(self, *, requested_as_of_ms: int, deadline: BatchDeadline) -> CoreStage: ...

    async def klines(
        self, symbols: tuple[str, ...], *, as_of_ms: int, deadline: BatchDeadline
    ) -> Mapping[str, Result[tuple[Candle, ...]]]: ...

    async def books(
        self, symbols: tuple[str, ...], *, reference_time_ms: int, deadline: BatchDeadline
    ) -> BookGateResult: ...

    async def premiums(
        self, symbols: tuple[str, ...], *, reference_time_ms: int, deadline: BatchDeadline
    ) -> PremiumGateResult: ...

    async def open_interest(
        self,
        symbols: tuple[str, ...],
        *,
        as_of_ms: int,
        reference_time_ms: int,
        deadline: BatchDeadline,
    ) -> Mapping[str, Result[OpenInterestChange]]: ...


class ConcretePipelineAdapter:
    """Strict B01/core→klines→book→selection→premium/OI→score/context pipeline."""

    def __init__(self, *, sources: PipelineSources, policy: PipelinePolicy) -> None:
        if policy.top_n < 0 or policy.top_n > 3:
            raise ValueError("top_n must be in [0, 3]")
        if policy.preliminary_composite_count + policy.preliminary_swing_count > 20:
            raise ValueError("preliminary enrichment cannot exceed 20")
        self._sources, self._policy = sources, policy

    async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot:
        core = await self._sources.core(requested_as_of_ms=as_of_ms, deadline=deadline)
        deadline.remaining()
        if core.as_of_ms != as_of_ms:
            raise ContractError("B01 finalized as_of differs from scheduled as_of")
        exchange_symbols = frozenset(core.exchange.symbols)
        if not core.tickers.eligible.keys() <= exchange_symbols:
            raise ContractError("ticker stage contains symbol outside exchange universe")
        ticker_symbols = tuple(
            sorted(
                symbol
                for symbol in core.tickers.eligible
                if symbol not in {"BTCUSDT", "ETHUSDT"}
                and symbol not in core.hourly_funding_symbols
            )
        )
        if not ticker_symbols:
            return PipelineSnapshot(
                (), build_market_context({}, all_candle_metrics={}), len(exchange_symbols), 0, 0, 0
            )

        kline_results = await self._sources.klines(
            ticker_symbols, as_of_ms=as_of_ms, deadline=deadline
        )
        deadline.remaining()
        if not set(kline_results).issubset(ticker_symbols):
            raise ContractError("kline stage contains unrequested symbol")
        kline_successful = sum(
            result.is_success
            for symbol, result in kline_results.items()
            if symbol in ticker_symbols
        )
        if (
            Decimal(kline_successful) / Decimal(len(ticker_symbols))
            < self._policy.minimum_kline_coverage
        ):
            raise ContractError("kline coverage below policy")
        all_metrics: dict[str, CandleMetrics] = {}
        for symbol in ticker_symbols:
            result = kline_results.get(symbol)
            if result is None or not result.is_success:
                continue
            assert result.value is not None
            try:
                metrics = calculate_candle_metrics(result.value)
            except MetricError:
                continue
            if abs(metrics.return_5m) < Decimal("5"):
                continue
            if (
                liquidity_gate(
                    metrics,
                    minimum_volume_5m=self._policy.minimum_volume_5m,
                    minimum_trade_count_5m=self._policy.minimum_trade_count_5m,
                )
                is None
            ):
                all_metrics[symbol] = metrics

        if not all_metrics:
            return PipelineSnapshot(
                (), build_market_context({}, all_candle_metrics={}),
                len(exchange_symbols), 0, len(ticker_symbols), kline_successful,
            )

        books = await self._sources.books(
            tuple(sorted(all_metrics)),
            reference_time_ms=core.reference_time_ms,
            deadline=deadline,
        )
        deadline.remaining()
        if not set(books.eligible).issubset(all_metrics):
            raise ContractError("book stage contains symbol without valid candles")
        universe = {
            symbol: UniverseCandidate(symbol, all_metrics[symbol], book)
            for symbol, book in books.eligible.items()
        }
        scored_universe = score_universe(universe)
        preliminary = select_preliminary(
            scored_universe,
            composite_count=self._policy.preliminary_composite_count,
            swing_count=self._policy.preliminary_swing_count,
        )
        if len(preliminary) > 20:
            raise ContractError("preliminary selection exceeded enrichment cap")
        preliminary_map = {candidate.symbol: candidate for candidate in preliminary}
        selected_symbols = tuple(candidate.symbol for candidate in preliminary)

        premiums = await self._sources.premiums(
            selected_symbols, reference_time_ms=core.reference_time_ms, deadline=deadline
        )
        deadline.remaining()
        if not set(premiums.eligible).issubset(selected_symbols):
            raise ContractError("premium stage contains unselected symbol")
        oi = await self._sources.open_interest(
            selected_symbols,
            as_of_ms=as_of_ms,
            reference_time_ms=core.reference_time_ms,
            deadline=deadline,
        )
        deadline.remaining()
        if not set(oi).issubset(selected_symbols):
            raise ContractError("OI stage contains unselected symbol")
        enriched, _rejected = assemble_enriched_candidates(
            preliminary_map, premiums=premiums, open_interest=oi
        )
        final = rank_final_candidates(
            score_enriched_candidates(enriched),
            minimum_score=self._policy.minimum_opportunity_score,
            limit=self._policy.top_n,
        )
        context = build_market_context(scored_universe, all_candle_metrics=all_metrics)
        return PipelineSnapshot(
            final.ranked,
            context,
            len(exchange_symbols),
            len(scored_universe),
            len(ticker_symbols),
            kline_successful,
        )


class ProductionPipelineSources:
    """Production public-REST acquisition using one client, governor, cache and deadline."""

    def __init__(
        self,
        *,
        client: BinanceHttpClient,
        governor: RequestWeightGovernor,
        exchange_cache: ExchangeInfoCache,
        settings: Settings,
        now_ms: Callable[[], int],
        max_clock_skew_ms: int = 5_000,
        on_universe: Callable[[frozenset[str]], None] = lambda _symbols: None,
    ) -> None:
        self._client, self._governor, self._cache = client, governor, exchange_cache
        self._settings, self._now_ms = settings, now_ms
        self._max_clock_skew_ms = max_clock_skew_ms
        self._on_universe = on_universe
        self._funding_intervals: Mapping[str, int] = {}
        self._funding_intervals_refresh_ms = 0
        self._funding_intervals_lock = asyncio.Lock()
        self._klines = KlineCollector(
            client=client,
            concurrency=settings.http_concurrency,
            batch_size=settings.kline_batch_size,
        )

    async def core(self, *, requested_as_of_ms: int, deadline: BatchDeadline) -> CoreStage:
        window = await fetch_batch_window(
            client=self._client,
            governor=self._governor,
            local_receive_time_ms=self._now_ms(),
            max_clock_skew_ms=self._max_clock_skew_ms,
            deadline=deadline,
        )
        if window.as_of_ms != requested_as_of_ms:
            raise ContractError("server finalized as_of differs from scheduler")

        exchange = await self._exchange(deadline)
        self._on_universe(frozenset(exchange.symbols))
        await self._governor.update_limit(exchange.request_weight_limit)
        ticker_payload = await self._client.get_json(
            "/fapi/v1/ticker/24hr", documented_weight=40, params=None, deadline=deadline
        )
        tickers = parse_and_filter_tickers(
            ticker_payload,
            universe=exchange.symbols,
            minimum_quote_volume=self._settings.min_24h_quote_volume,
        )
        reference_time_ms = self._now_ms()
        if reference_time_ms < window.server_time_ms:
            raise ContractError("snapshot reference time precedes synchronized server time")
        await self._refresh_funding_intervals(deadline)
        hourly_symbols = frozenset(
            symbol for symbol, interval in self._funding_intervals.items() if interval == 1
        )
        return CoreStage(window.as_of_ms, reference_time_ms, exchange, tickers, hourly_symbols)

    async def _exchange(self, deadline: BatchDeadline) -> ExchangeSnapshot:
        async def load_exchange() -> ExchangeSnapshot:
            payload = await self._client.get_json(
                "/fapi/v1/exchangeInfo", documented_weight=1, deadline=deadline
            )
            return parse_exchange_info(payload)

        return await self._cache.get(load_exchange)

    async def lookup(self, symbol: str, deadline: BatchDeadline) -> str:
        exchange = await self._exchange(deadline)
        if symbol not in exchange.symbols:
            return f"{symbol} · Không tìm thấy hợp đồng USDT Perpetual đang giao dịch."
        now = parse_server_time(await self._client.get_json(
            "/fapi/v1/time", documented_weight=1, deadline=deadline
        ))
        as_of = now // 300_000 * 300_000
        symbols = (symbol,)
        result = (await self.klines(symbols, as_of_ms=as_of, deadline=deadline))[symbol]
        if result.value is None:
            return f"{symbol} · Chưa đủ dữ liệu nến 1 phút."
        metrics = calculate_candle_metrics(result.value)
        await self._refresh_funding_intervals(deadline)
        ref = self._now_ms()
        books = await self.books(symbols, reference_time_ms=ref, deadline=deadline)
        premiums = await self.premiums(symbols, reference_time_ms=ref, deadline=deadline)
        oi = (await self.open_interest(
            symbols, as_of_ms=as_of, reference_time_ms=self._now_ms(), deadline=deadline
        ))[symbol].value
        book, premium = books.eligible.get(symbol), premiums.eligible.get(symbol)
        zone = ZoneInfo(self._settings.display_timezone)
        funding = "N/A"
        if premium is not None:
            next_time = (
                datetime.fromtimestamp(premium.next_funding_time_ms / 1000, zone).strftime(
                    "%H:%M %Z"
                ) if premium.next_funding_time_ms else "N/A"
            )
            funding = (
                f"{premium.funding_rate_percent:+.4f}% / {premium.funding_interval_hours}h"
                f" · Next {next_time}"
            )
        spread = "N/A" if book is None else f"{book.spread_bps:.2f} bps"
        oi_text = "N/A" if oi is None else f"{oi.change_percent:+.2f}%"
        stamp = datetime.fromtimestamp(as_of / 1000, zone).strftime("%H:%M %Z")
        return (
            f"<b>{symbol} · Futures 5m</b> · {stamp}\n"
            f"Swing 1/5/15m {metrics.swing_1m:.2f}% / {metrics.swing_5m:.2f}% / "
            f"{metrics.swing_15m:.2f}% · Ret 5m {metrics.return_5m:+.2f}%\n"
            f"RVOL {metrics.rvol:.2f}x · Activity {metrics.activity_ratio:.2f}x · OI {oi_text}\n"
            f"Funding {funding} · Spread {spread}\n"
            f"Price {metrics.last_price:.8f} · "
            f'<a href="https://www.binance.com/en/futures/{symbol}">Binance Futures</a>'
        )

    async def klines(
        self, symbols: tuple[str, ...], *, as_of_ms: int, deadline: BatchDeadline
    ) -> Mapping[str, Result[tuple[Candle, ...]]]:
        return await self._klines.collect(symbols, as_of_ms=as_of_ms, deadline=deadline)

    async def books(
        self, symbols: tuple[str, ...], *, reference_time_ms: int, deadline: BatchDeadline
    ) -> BookGateResult:
        del reference_time_ms
        payload = await self._client.get_json(
            "/fapi/v1/ticker/bookTicker", documented_weight=5, params=None, deadline=deadline
        )
        return parse_and_gate_books(
            payload,
            universe=symbols,
            reference_time_ms=self._now_ms(),
            maximum_age_ms=self._settings.market_snapshot_max_age_seconds * 1_000,
            maximum_spread_bps=self._settings.max_spread_bps,
            minimum_top_book_notional=self._settings.min_top_book_notional,
        )

    async def premiums(
        self, symbols: tuple[str, ...], *, reference_time_ms: int, deadline: BatchDeadline
    ) -> PremiumGateResult:
        del reference_time_ms
        payload = await self._client.get_json(
            "/fapi/v1/premiumIndex", documented_weight=10, params=None, deadline=deadline
        )
        return parse_and_gate_premiums(
            payload,
            symbols=symbols,
            reference_time_ms=self._now_ms(),
            maximum_age_ms=self._settings.market_snapshot_max_age_seconds * 1_000,
            funding_intervals=self._funding_intervals,
        )

    async def _refresh_funding_intervals(self, deadline: BatchDeadline) -> None:
        if self._now_ms() - self._funding_intervals_refresh_ms < 30 * 60_000:
            return
        async with self._funding_intervals_lock:
            if self._now_ms() - self._funding_intervals_refresh_ms < 30 * 60_000:
                return
            payload = await self._client.get_json(
                "/fapi/v1/fundingInfo", documented_weight=0, params=None, deadline=deadline
            )
            self._funding_intervals = parse_funding_intervals(payload)
            self._funding_intervals_refresh_ms = self._now_ms()

    async def open_interest(
        self,
        symbols: tuple[str, ...],
        *,
        as_of_ms: int,
        reference_time_ms: int,
        deadline: BatchDeadline,
    ) -> Mapping[str, Result[OpenInterestChange]]:
        return await collect_open_interest_changes(
            client=self._client,
            symbols=symbols,
            as_of_ms=as_of_ms,
            reference_time_ms=reference_time_ms,
            stale_tolerance_ms=self._settings.oi_stale_tolerance_seconds * 1_000,
            deadline=deadline,
            concurrency=self._settings.http_concurrency,
        )
