"""Concrete domain pipeline wiring acquisition stages to deterministic scoring."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from .binance_http import BatchDeadline, ContractError
from .book import BookGateResult
from .candle_metrics import CandleMetrics, MetricError, calculate_candle_metrics, liquidity_gate
from .domain import Result
from .klines import Candle
from .liquidity import LiquidityGateResult
from .open_interest import OpenInterestChange
from .orchestration import PipelineSnapshot
from .premium import PremiumGateResult
from .scoring import assemble_enriched_candidates, rank_final_candidates, score_enriched_candidates
from .selection import UniverseCandidate, build_market_context, score_universe, select_preliminary
from .universe import ExchangeSnapshot


@dataclass(frozen=True, slots=True)
class CoreStage:
    as_of_ms: int
    reference_time_ms: int
    exchange: ExchangeSnapshot
    tickers: LiquidityGateResult


@dataclass(frozen=True, slots=True)
class PipelinePolicy:
    minimum_volume_5m: Decimal
    minimum_trade_count_5m: int
    minimum_opportunity_score: Decimal
    top_n: int = 3
    preliminary_composite_count: int = 15
    preliminary_swing_count: int = 5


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
        ticker_symbols = tuple(sorted(core.tickers.eligible))
        if not set(ticker_symbols).issubset(exchange_symbols):
            raise ContractError("ticker stage contains symbol outside exchange universe")
        if not ticker_symbols:
            return PipelineSnapshot((), build_market_context({}, all_candle_metrics={}), 0, 0, 0, 0)

        kline_results = await self._sources.klines(
            ticker_symbols, as_of_ms=as_of_ms, deadline=deadline
        )
        deadline.remaining()
        if not set(kline_results).issubset(ticker_symbols):
            raise ContractError("kline stage contains unrequested symbol")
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
            if (
                liquidity_gate(
                    metrics,
                    minimum_volume_5m=self._policy.minimum_volume_5m,
                    minimum_trade_count_5m=self._policy.minimum_trade_count_5m,
                )
                is None
            ):
                all_metrics[symbol] = metrics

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
            sum(
                result.is_success
                for symbol, result in kline_results.items()
                if symbol in ticker_symbols
            ),
        )
