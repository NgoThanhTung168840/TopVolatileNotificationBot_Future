from __future__ import annotations

import math
from dataclasses import replace
from decimal import Decimal

import pytest

from top_futures_notification_bot.trend_calibration import TrendScoreResult
from top_futures_notification_bot.trend_features import TrendCandle, TrendDirection
from top_futures_notification_bot.trend_queue import TrendCandidate
from top_futures_notification_bot.trend_verifier import (
    TrendExecutionEvidence,
    TrendIpBanned,
    TrendRateLimited,
    TrendRestVerifier,
    TrendVerificationResult,
    TrendVerifyReason,
)

HASH = "a" * 64
MINUTE = 60_000
START = 1_800_000_000_000
CLOSE = START + 75 * MINUTE - 1
EVALUATION = CLOSE + 10_000


def run_immediate(coroutine: object) -> object:
    """Drive coroutines whose fake dependencies complete without suspension."""
    try:
        coroutine.send(None)  # type: ignore[attr-defined]
    except StopIteration as completed:
        return completed.value
    raise AssertionError("test coroutine unexpectedly suspended")


def candles() -> tuple[TrendCandle, ...]:
    result = []
    for index in range(75):
        price = Decimal("100") + Decimal(index) / 100
        open_time = START + index * MINUTE
        result.append(
            TrendCandle(
                "ABCUSDT",
                open_time,
                open_time + MINUTE - 1,
                price,
                price + 1,
                price - 1,
                price,
                Decimal("1000"),
                100,
                True,
                open_time + MINUTE - 1,
            )
        )
    return tuple(result)


def candidate() -> TrendCandidate:
    return TrendCandidate(
        "ABCUSDT", TrendDirection.UP, EVALUATION, 1, 80, HASH, START + 74 * MINUTE, CLOSE, True
    )


def execution(**updates: float | int) -> TrendExecutionEvidence:
    values: dict[str, float | int] = {
        "last_price": 100.0,
        "mark_price": 100.0,
        "bid_price": 99.99,
        "ask_price": 100.01,
        "spread_bps": 2.0,
        "top_book_notional": 100_000.0,
        "age_ms": 100,
    }
    values.update(updates)
    return TrendExecutionEvidence(**values)  # type: ignore[arg-type]


def verifier(
    *,
    series: tuple[TrendCandle, ...] | None = None,
    execution_value: TrendExecutionEvidence | Exception | None = None,
    score: TrendScoreResult | None = None,
    now: int = EVALUATION,
) -> TrendRestVerifier:
    async def load_candles(symbol: str, evaluation: int) -> tuple[TrendCandle, ...]:
        return series if series is not None else candles()

    async def load_execution(symbol: str) -> TrendExecutionEvidence:
        if isinstance(execution_value, Exception):
            raise execution_value
        return execution_value or execution()

    scored = score or TrendScoreResult(TrendDirection.UP, 80, None, ())
    return TrendRestVerifier(
        candles=load_candles,
        execution=load_execution,
        score=lambda features, snapshot: scored,
        universe=lambda: {"ABCUSDT"},
        generation=lambda: 1,
        now_ms=lambda: now,
        tick_size=lambda symbol: Decimal("0.01"),
        policy_hash=HASH,
        maximum_age_ms=30_000,
        score_tolerance=1,
        max_spread_bps=5,
        min_top_book_notional=10_000,
        max_last_mark_bps=100,
        max_execution_age_ms=2_000,
    )


def test_verifier_happy_allows_evaluation_grace() -> None:
    result = run_immediate(verifier().verify(candidate()))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is None and result.verification is not None


@pytest.mark.parametrize(
    "reason,value",
    [
        (TrendVerifyReason.TIMEOUT, TimeoutError()),
        (TrendVerifyReason.RATE_LIMITED, TrendRateLimited()),
        (TrendVerifyReason.BANNED, TrendIpBanned()),
        (TrendVerifyReason.SCHEMA_MISMATCH, ValueError()),
    ],
)
def test_verifier_network_failures_are_closed(reason: TrendVerifyReason, value: Exception) -> None:
    result = run_immediate(verifier(execution_value=value).verify(candidate()))
    assert isinstance(result, TrendVerificationResult) and result.reason is reason


def test_verifier_gap_and_wrong_final_identity_are_closed() -> None:
    series = list(candles())
    series[30] = replace(series[30], open_time_ms=series[30].open_time_ms + MINUTE)
    result = run_immediate(verifier(series=tuple(series)).verify(candidate()))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.SCHEMA_MISMATCH
    wrong = replace(
        candidate(),
        final_open_time_ms=candidate().final_open_time_ms - MINUTE,
        candle_close_time_ms=candidate().candle_close_time_ms - MINUTE,
    )
    result = run_immediate(verifier().verify(wrong))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.CANDLE_CONTRACT


@pytest.mark.parametrize(
    "change",
    [
        {"is_closed": False},
        {"source_event_time_ms": EVALUATION + 1},
    ],
)
def test_verifier_open_or_future_candle_is_closed(change: dict[str, object]) -> None:
    series = list(candles())
    series[-1] = replace(series[-1], **change)
    result = run_immediate(verifier(series=tuple(series)).verify(candidate()))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.SCHEMA_MISMATCH


def test_verifier_stale_drift_direction_and_nonfinite_are_closed() -> None:
    result = run_immediate(verifier(now=EVALUATION + 31_000).verify(candidate()))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.STALE_CANDIDATE
    drift = TrendScoreResult(TrendDirection.UP, 70, None, ())
    result = run_immediate(verifier(score=drift).verify(candidate()))
    assert (
        isinstance(result, TrendVerificationResult)
        and result.reason is TrendVerifyReason.SCORE_DRIFT
    )
    down = TrendScoreResult(TrendDirection.DOWN, 80, None, ())
    result = run_immediate(verifier(score=down).verify(candidate()))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.DIRECTION_CONFLICT
    bad = execution(last_price=math.nan)
    result = run_immediate(verifier(execution_value=bad).verify(candidate()))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.EXECUTION_GATE


def test_verifier_requires_confirmation_ready() -> None:
    result = run_immediate(verifier().verify(replace(candidate(), confirmation_ready=False)))
    assert isinstance(result, TrendVerificationResult)
    assert result.reason is TrendVerifyReason.SCORE_DRIFT
