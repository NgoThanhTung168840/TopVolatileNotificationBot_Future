"""Enrichment assembly, Opportunity Score components and final Top 3 ranking."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from .domain import ReasonCode, Result
from .open_interest import OpenInterestChange
from .percentiles import average_rank_percentiles
from .premium import PremiumGateResult, PremiumSnapshot
from .selection import PreliminaryCandidate


@dataclass(frozen=True, slots=True)
class EnrichedCandidate:
    preliminary: PreliminaryCandidate
    premium: PremiumSnapshot
    open_interest: OpenInterestChange


@dataclass(frozen=True, slots=True)
class ScoredCandidate:
    symbol: str
    preliminary: PreliminaryCandidate
    premium: PremiumSnapshot
    open_interest: OpenInterestChange
    volatility: Decimal
    relative_volume: Decimal
    trade_activity: Decimal
    oi_activity: Decimal
    execution_quality: Decimal
    opportunity_score: Decimal


@dataclass(frozen=True, slots=True)
class FinalRanking:
    ranked: tuple[ScoredCandidate, ...]
    rejected: Mapping[str, ReasonCode]


def assemble_enriched_candidates(
    preliminary: Mapping[str, PreliminaryCandidate],
    *,
    premiums: PremiumGateResult,
    open_interest: Mapping[str, Result[OpenInterestChange]],
) -> tuple[Mapping[str, EnrichedCandidate], Mapping[str, ReasonCode]]:
    enriched: dict[str, EnrichedCandidate] = {}
    rejected: dict[str, ReasonCode] = {}
    for symbol, candidate in preliminary.items():
        premium = premiums.eligible.get(symbol)
        if premium is None:
            rejected[symbol] = premiums.rejected.get(symbol, ReasonCode.MISSING_PREMIUM)
            continue
        oi_result = open_interest.get(symbol)
        if oi_result is None:
            rejected[symbol] = ReasonCode.MISSING_OI_CURRENT
            continue
        if not oi_result.is_success:
            assert oi_result.reason is not None
            rejected[symbol] = oi_result.reason
            continue
        assert oi_result.value is not None
        enriched[symbol] = EnrichedCandidate(candidate, premium, oi_result.value)
    return MappingProxyType(enriched), MappingProxyType(rejected)


def score_enriched_candidates(
    candidates: Mapping[str, EnrichedCandidate],
) -> Mapping[str, ScoredCandidate]:
    """Score only the fully enriched cohort; Wave-4 universe percentiles are preserved."""

    if not candidates:
        return {}
    oi_pct = average_rank_percentiles(
        {
            symbol: abs(candidate.open_interest.change_percent)
            for symbol, candidate in candidates.items()
        }
    )
    inverse_spread_pct = average_rank_percentiles(
        {symbol: -candidate.preliminary.book.spread_bps for symbol, candidate in candidates.items()}
    )
    notional_pct = average_rank_percentiles(
        {
            symbol: (Decimal("1") + candidate.preliminary.book.top_book_notional).log10()
            for symbol, candidate in candidates.items()
        }
    )
    scored: dict[str, ScoredCandidate] = {}
    for symbol, candidate in candidates.items():
        preliminary = candidate.preliminary
        volatility = (
            Decimal("0.20") * preliminary.swing_1m_percentile
            + Decimal("0.50") * preliminary.swing_5m_percentile
            + Decimal("0.30") * preliminary.swing_15m_percentile
        )
        execution = (
            Decimal("0.70") * inverse_spread_pct[symbol] + Decimal("0.30") * notional_pct[symbol]
        )
        opportunity = (
            Decimal("0.40") * volatility
            + Decimal("0.20") * preliminary.rvol_percentile
            + Decimal("0.15") * preliminary.activity_percentile
            + Decimal("0.15") * oi_pct[symbol]
            + Decimal("0.10") * execution
        )
        scored[symbol] = ScoredCandidate(
            symbol,
            preliminary,
            candidate.premium,
            candidate.open_interest,
            volatility,
            preliminary.rvol_percentile,
            preliminary.activity_percentile,
            oi_pct[symbol],
            execution,
            opportunity,
        )
    return MappingProxyType(scored)


def rank_final_candidates(
    candidates: Mapping[str, ScoredCandidate],
    *,
    minimum_score: Decimal,
    limit: int = 3,
) -> FinalRanking:
    if minimum_score < 0 or not 0 <= limit <= 3:
        raise ValueError("final ranking requires non-negative score and limit in [0, 3]")
    qualified: list[ScoredCandidate] = []
    rejected: dict[str, ReasonCode] = {}
    for symbol, candidate in candidates.items():
        if candidate.opportunity_score < minimum_score:
            rejected[symbol] = ReasonCode.BELOW_MIN_OPPORTUNITY_SCORE
        else:
            qualified.append(candidate)
    qualified.sort(
        key=lambda candidate: (
            -candidate.opportunity_score,
            -candidate.volatility,
            -candidate.relative_volume,
            -candidate.oi_activity,
            -candidate.preliminary.metrics.volume_5m,
            candidate.symbol,
        )
    )
    return FinalRanking(tuple(qualified[:limit]), MappingProxyType(rejected))
