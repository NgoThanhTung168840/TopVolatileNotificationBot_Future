"""Fail-closed REST re-verification contract for trend candidates."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from .trend_calibration import TrendScoreResult
from .trend_features import TrendCandle, TrendFeatureEvaluation, evaluate_trend_features
from .trend_queue import TrendCandidate


class TrendVerifyReason(StrEnum):
    STALE_CANDIDATE = "TREND_STALE_CANDIDATE"
    GENERATION_CHANGED = "TREND_GENERATION_CHANGED"
    OUTSIDE_UNIVERSE = "TREND_OUTSIDE_UNIVERSE"
    CANDLE_CONTRACT = "TREND_CANDLE_CONTRACT"
    POLICY_MISMATCH = "TREND_POLICY_MISMATCH"
    SCORE_DRIFT = "TREND_SCORE_DRIFT"
    DIRECTION_CONFLICT = "TREND_DIRECTION_CONFLICT"
    EXECUTION_GATE = "TREND_EXECUTION_GATE"
    TIMEOUT = "TREND_VERIFY_TIMEOUT"
    RATE_LIMITED = "TREND_RATE_LIMITED"
    BANNED = "TREND_BANNED_418"
    SCHEMA_MISMATCH = "TREND_SCHEMA_MISMATCH"


class TrendRateLimited(RuntimeError):
    pass


class TrendIpBanned(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class TrendExecutionEvidence:
    last_price: float
    mark_price: float
    bid_price: float
    ask_price: float
    spread_bps: float
    top_book_notional: float
    age_ms: int
    funding_rate_percent: float = 0.0
    funding_interval_hours: int = 8
    next_funding_time_ms: int = 0


@dataclass(frozen=True, slots=True)
class TrendVerification:
    candidate: TrendCandidate
    features: TrendFeatureEvaluation
    score: TrendScoreResult
    execution: TrendExecutionEvidence
    verified_at_ms: int


@dataclass(frozen=True, slots=True)
class TrendVerificationResult:
    verification: TrendVerification | None
    reason: TrendVerifyReason | None


class TrendRestVerifier:
    """Verify only queued candidates; callers supply the frozen T2 scorer."""

    def __init__(
        self,
        *,
        candles: Callable[[str, int], Awaitable[Sequence[TrendCandle]]],
        execution: Callable[[str], Awaitable[TrendExecutionEvidence]],
        score: Callable[[TrendFeatureEvaluation, TrendExecutionEvidence], TrendScoreResult],
        universe: Callable[[], set[str]],
        generation: Callable[[], int],
        now_ms: Callable[[], int],
        tick_size: Callable[[str], object],
        policy_hash: str,
        maximum_age_ms: int,
        score_tolerance: float,
        max_spread_bps: float,
        min_top_book_notional: float,
        max_last_mark_bps: float,
        max_execution_age_ms: int,
    ) -> None:
        if len(policy_hash) != 64 or maximum_age_ms <= 0 or score_tolerance < 0:
            raise ValueError("invalid verifier contract")
        self._candles, self._execution, self._score = candles, execution, score
        self._universe, self._generation, self._now_ms = universe, generation, now_ms
        self._tick_size, self._policy_hash = tick_size, policy_hash
        self._max_age, self._tolerance = maximum_age_ms, score_tolerance
        self._max_spread, self._min_notional = max_spread_bps, min_top_book_notional
        self._max_last_mark, self._max_execution_age = max_last_mark_bps, max_execution_age_ms

    async def verify(self, candidate: TrendCandidate) -> TrendVerificationResult:
        try:
            if not candidate.confirmation_ready:
                return TrendVerificationResult(None, TrendVerifyReason.SCORE_DRIFT)
            if candidate.policy_hash != self._policy_hash:
                return TrendVerificationResult(None, TrendVerifyReason.POLICY_MISMATCH)
            if candidate.generation != self._generation():
                return TrendVerificationResult(None, TrendVerifyReason.GENERATION_CHANGED)
            if candidate.symbol not in self._universe():
                return TrendVerificationResult(None, TrendVerifyReason.OUTSIDE_UNIVERSE)
            now = self._now_ms()
            if not 0 <= now - candidate.evaluation_time_ms <= self._max_age:
                return TrendVerificationResult(None, TrendVerifyReason.STALE_CANDIDATE)
            candles: Sequence[TrendCandle] = await self._candles(
                candidate.symbol, candidate.evaluation_time_ms
            )
            if len(candles) != 75:
                return TrendVerificationResult(None, TrendVerifyReason.CANDLE_CONTRACT)
            if (
                candles[-1].open_time_ms != candidate.final_open_time_ms
                or candles[-1].close_time_ms != candidate.candle_close_time_ms
            ):
                return TrendVerificationResult(None, TrendVerifyReason.CANDLE_CONTRACT)
            tick = self._tick_size(candidate.symbol)
            if not isinstance(tick, Decimal):
                return TrendVerificationResult(None, TrendVerifyReason.SCHEMA_MISMATCH)
            features = evaluate_trend_features(
                candles, evaluation_time_ms=candidate.evaluation_time_ms, tick_size=tick
            )
            execution: TrendExecutionEvidence = await self._execution(candidate.symbol)
            execution_values = (
                execution.last_price,
                execution.mark_price,
                execution.bid_price,
                execution.ask_price,
                execution.spread_bps,
                execution.top_book_notional,
            )
            if (
                any(not math.isfinite(value) or value < 0 for value in execution_values)
                or execution.age_ms < 0
                or execution.age_ms > self._max_execution_age
                or execution.last_price <= 0
                or execution.spread_bps > self._max_spread
                or execution.top_book_notional < self._min_notional
                or execution.mark_price <= 0
                or execution.bid_price <= 0
                or execution.ask_price < execution.bid_price
                or abs(execution.last_price - execution.mark_price) / execution.mark_price * 10_000
                > self._max_last_mark
            ):
                return TrendVerificationResult(None, TrendVerifyReason.EXECUTION_GATE)
            scored = self._score(features, execution)
            if not math.isfinite(scored.score) or not 0 <= scored.score <= 100:
                return TrendVerificationResult(None, TrendVerifyReason.SCHEMA_MISMATCH)
            if scored.vetoes:
                return TrendVerificationResult(None, TrendVerifyReason.EXECUTION_GATE)
            if scored.direction is not candidate.direction:
                return TrendVerificationResult(None, TrendVerifyReason.DIRECTION_CONFLICT)
            if abs(scored.score - candidate.score) > self._tolerance:
                return TrendVerificationResult(None, TrendVerifyReason.SCORE_DRIFT)
            if candidate.generation != self._generation():
                return TrendVerificationResult(None, TrendVerifyReason.GENERATION_CHANGED)
            return TrendVerificationResult(
                TrendVerification(candidate, features, scored, execution, now), None
            )
        except TimeoutError:
            return TrendVerificationResult(None, TrendVerifyReason.TIMEOUT)
        except TrendRateLimited:
            return TrendVerificationResult(None, TrendVerifyReason.RATE_LIMITED)
        except TrendIpBanned:
            return TrendVerificationResult(None, TrendVerifyReason.BANNED)
        except Exception:
            return TrendVerificationResult(None, TrendVerifyReason.SCHEMA_MISMATCH)
