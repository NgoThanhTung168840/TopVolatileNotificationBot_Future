"""Universe scoring, deterministic Top 15+5 selection and market context."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from .book import BookSnapshot
from .candle_metrics import CandleMetrics
from .percentiles import average_rank_percentiles


@dataclass(frozen=True, slots=True)
class UniverseCandidate:
    symbol: str
    metrics: CandleMetrics
    book: BookSnapshot


@dataclass(frozen=True, slots=True)
class PreliminaryCandidate:
    symbol: str
    metrics: CandleMetrics
    book: BookSnapshot
    swing_1m_percentile: Decimal
    swing_5m_percentile: Decimal
    swing_15m_percentile: Decimal
    rvol_percentile: Decimal
    activity_percentile: Decimal
    preliminary_score: Decimal
    swing_rank: int

    def __post_init__(self) -> None:
        for name, value in (
            ("swing_1m_percentile", self.swing_1m_percentile),
            ("swing_15m_percentile", self.swing_15m_percentile),
        ):
            if not value.is_finite() or not Decimal("0") <= value <= Decimal("100"):
                raise ValueError(f"{name} must be finite and in [0, 100]")


@dataclass(frozen=True, slots=True)
class MarketBreadth:
    up: int
    down: int
    flat: int
    median_swing_5m: Decimal | None
    rvol_above_two: int


@dataclass(frozen=True, slots=True)
class CandleContext:
    return_5m: Decimal
    swing_5m: Decimal
    rvol: Decimal


@dataclass(frozen=True, slots=True)
class MarketContext:
    breadth: MarketBreadth
    btc: CandleContext | None
    eth: CandleContext | None


def score_universe(
    candidates: Mapping[str, UniverseCandidate],
) -> Mapping[str, PreliminaryCandidate]:
    if not candidates:
        return {}
    swing_pct = average_rank_percentiles(
        {symbol: candidate.metrics.swing_5m for symbol, candidate in candidates.items()}
    )
    swing_1m_pct = average_rank_percentiles(
        {symbol: candidate.metrics.swing_1m for symbol, candidate in candidates.items()}
    )
    swing_15m_pct = average_rank_percentiles(
        {symbol: candidate.metrics.swing_15m for symbol, candidate in candidates.items()}
    )
    rvol_pct = average_rank_percentiles(
        {symbol: candidate.metrics.rvol for symbol, candidate in candidates.items()}
    )
    activity_pct = average_rank_percentiles(
        {symbol: candidate.metrics.activity_ratio for symbol, candidate in candidates.items()}
    )
    swing_order = sorted(
        candidates.values(),
        key=lambda candidate: (
            -candidate.metrics.swing_5m,
            -candidate.metrics.volume_5m,
            candidate.symbol,
        ),
    )
    swing_ranks = {candidate.symbol: index for index, candidate in enumerate(swing_order, 1)}
    return {
        symbol: PreliminaryCandidate(
            symbol=symbol,
            metrics=candidate.metrics,
            book=candidate.book,
            swing_5m_percentile=swing_pct[symbol],
            rvol_percentile=rvol_pct[symbol],
            activity_percentile=activity_pct[symbol],
            preliminary_score=(
                Decimal("0.50") * swing_pct[symbol]
                + Decimal("0.30") * rvol_pct[symbol]
                + Decimal("0.20") * activity_pct[symbol]
            ),
            swing_rank=swing_ranks[symbol],
            swing_1m_percentile=swing_1m_pct[symbol],
            swing_15m_percentile=swing_15m_pct[symbol],
        )
        for symbol, candidate in candidates.items()
    }


def select_preliminary(
    candidates: Mapping[str, PreliminaryCandidate],
    *,
    composite_count: int = 15,
    swing_count: int = 5,
) -> tuple[PreliminaryCandidate, ...]:
    if composite_count < 0 or swing_count < 0:
        raise ValueError("selection counts must be non-negative")

    def tie(candidate: PreliminaryCandidate) -> tuple[Decimal, Decimal, str]:
        return (
            -candidate.metrics.swing_5m,
            -candidate.metrics.volume_5m,
            candidate.symbol,
        )

    composite = sorted(
        candidates.values(), key=lambda candidate: (-candidate.preliminary_score, *tie(candidate))
    )[:composite_count]
    if swing_count == 0:
        return tuple(composite)
    selected = list(composite)
    selected_symbols = {candidate.symbol for candidate in selected}
    for candidate in sorted(candidates.values(), key=tie):
        if candidate.symbol not in selected_symbols:
            selected.append(candidate)
            selected_symbols.add(candidate.symbol)
            if len(selected) == len(composite) + swing_count:
                break
    return tuple(selected)


def build_market_context(
    eligible: Mapping[str, PreliminaryCandidate],
    *,
    all_candle_metrics: Mapping[str, CandleMetrics],
) -> MarketContext:
    metrics = [candidate.metrics for candidate in eligible.values()]
    breadth = MarketBreadth(
        up=sum(metric.return_5m > 0 for metric in metrics),
        down=sum(metric.return_5m < 0 for metric in metrics),
        flat=sum(metric.return_5m == 0 for metric in metrics),
        median_swing_5m=(median(metric.swing_5m for metric in metrics) if metrics else None),
        rvol_above_two=sum(metric.rvol > 2 for metric in metrics),
    )

    def context(symbol: str) -> CandleContext | None:
        metric = all_candle_metrics.get(symbol)
        return (
            None
            if metric is None
            else CandleContext(metric.return_5m, metric.swing_5m, metric.rvol)
        )

    return MarketContext(breadth=breadth, btc=context("BTCUSDT"), eth=context("ETHUSDT"))
