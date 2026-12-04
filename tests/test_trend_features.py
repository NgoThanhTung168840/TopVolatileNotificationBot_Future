from __future__ import annotations

import math
from dataclasses import replace
from decimal import Decimal

import pytest

from top_futures_notification_bot.trend_features import (
    MINUTE_MS,
    TrendCandle,
    TrendDirection,
    TrendFeatureError,
    TrendFeatureEvaluation,
    TrendFeatureReason,
    evaluate_trend_features,
)

START = 1_800_000_000_000


def candles(
    *, scale: Decimal = Decimal(1), evaluation_steps: list[Decimal] | None = None
) -> tuple[TrendCandle, ...]:
    steps = evaluation_steps or [Decimal("0.002")] * 14
    prices = [Decimal(100)]
    for index in range(74):
        change = Decimal("0.0001") * Decimal(1 if index % 2 == 0 else -1)
        if index >= 60:
            change = steps[index - 60]
        prices.append(prices[-1] * (Decimal(1) + change))
    result = []
    for index, close in enumerate(prices):
        open_ = prices[index - 1] if index else close
        high = max(open_, close) * Decimal("1.0002")
        low = min(open_, close) * Decimal("0.9998")
        open_time = START + index * MINUTE_MS
        result.append(
            TrendCandle(
                symbol="TESTUSDT",
                open_time_ms=open_time,
                close_time_ms=open_time + MINUTE_MS - 1,
                open=open_ * scale,
                high=high * scale,
                low=low * scale,
                close=close * scale,
                quote_volume=Decimal(1000 + index),
                trade_count=100 + index,
                is_closed=True,
                source_event_time_ms=open_time + MINUTE_MS - 1,
            )
        )
    return tuple(result)


def evaluate(items: tuple[TrendCandle, ...], *, tick: str = "0.0001") -> TrendFeatureEvaluation:
    return evaluate_trend_features(
        items,
        evaluation_time_ms=items[-1].close_time_ms,
        tick_size=Decimal(tick),
    )


def test_t1_warmup_74_75_and_76_uses_latest_causal_slice() -> None:
    items = candles()
    with pytest.raises(TrendFeatureError) as caught:
        evaluate(items[:-1])
    assert caught.value.reason is TrendFeatureReason.INSUFFICIENT_WARMUP
    expected = evaluate(items)
    old = replace(items[0], open_time_ms=items[0].open_time_ms - MINUTE_MS)
    assert evaluate((old, *items)).windows == expected.windows


def test_t1_window_sizes_direction_and_perfect_trend_fit() -> None:
    result = evaluate(candles())
    assert [item.minutes for item in result.windows] == [5, 10, 15]
    for window in result.windows:
        assert window.direction is TrendDirection.UP
        assert window.r_squared > 0.999
        assert window.directional_efficiency == 1
        assert window.progressive_close_ratio == 1
        assert window.structure == 1


def test_t1_flat_is_finite_except_explicit_quality_veto_infinity() -> None:
    result = evaluate(candles(evaluation_steps=[Decimal(0)] * 14))
    for window in result.windows:
        assert window.direction is TrendDirection.NEUTRAL
        assert window.r_squared == 0
        assert window.directional_efficiency == 0
        assert window.single_candle_contribution.is_infinite()
        assert window.pullback_ratio.is_infinite()
        assert math.isfinite(window.slope_strength)


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (
            lambda xs: (*xs[:20], replace(xs[20], open_time_ms=xs[19].open_time_ms), *xs[21:]),
            TrendFeatureReason.DUPLICATE_CANDLE,
        ),
        (
            lambda xs: (
                *xs[:20],
                replace(
                    xs[20],
                    open_time_ms=xs[20].open_time_ms + 1,
                    close_time_ms=xs[20].close_time_ms + 1,
                ),
                *xs[21:],
            ),
            TrendFeatureReason.CANDLE_GAP,
        ),
        (
            lambda xs: (*xs[:-1], replace(xs[-1], is_closed=False)),
            TrendFeatureReason.OPEN_OR_FUTURE_CANDLE,
        ),
        (lambda xs: (*xs[:-1], replace(xs[-1], low=Decimal(0))), TrendFeatureReason.INVALID_OHLC),
    ],
)
def test_t1_contract_rejections(mutation, reason: TrendFeatureReason) -> None:  # type: ignore[no-untyped-def]
    items = candles()
    with pytest.raises(TrendFeatureError) as caught:
        evaluate(tuple(mutation(items)))
    assert caught.value.reason is reason


def test_t1_scale_invariance() -> None:
    original = evaluate(candles())
    scaled = evaluate(candles(scale=Decimal(1000)), tick="0.1")
    for left, right in zip(original.windows, scaled.windows, strict=True):
        assert left.direction == right.direction
        assert left.r_squared == pytest.approx(right.r_squared, abs=1e-12)
        assert left.directional_efficiency == right.directional_efficiency
        assert left.progressive_close_ratio == right.progressive_close_ratio
        assert left.structure == right.structure


def test_t1_log_return_mirror_is_symmetric() -> None:
    up = [Decimal("0.003"), Decimal("0.002"), Decimal("0.004")] * 4 + [Decimal("0.002")] * 2
    down = [Decimal(1) / (Decimal(1) + item) - Decimal(1) for item in up]
    positive, negative = (
        evaluate(candles(evaluation_steps=up)),
        evaluate(candles(evaluation_steps=down)),
    )
    for left, right in zip(positive.windows, negative.windows, strict=True):
        assert left.direction is TrendDirection.UP
        assert right.direction is TrendDirection.DOWN
        assert abs(left.net_log_return) == pytest.approx(abs(right.net_log_return), abs=1e-12)
        assert left.projected_move == pytest.approx(right.projected_move, abs=1e-12)
        assert left.r_squared == pytest.approx(right.r_squared, abs=1e-12)


def test_t1_no_lookahead_ignores_appended_future() -> None:
    items = candles()
    expected = evaluate(items)
    future = replace(
        items[-1],
        open_time_ms=items[-1].open_time_ms + MINUTE_MS,
        close_time_ms=items[-1].close_time_ms + MINUTE_MS,
        source_event_time_ms=items[-1].source_event_time_ms + MINUTE_MS,
        close=Decimal(100000),
        high=Decimal(100000),
        low=Decimal(99999),
        open=Decimal(99999),
    )
    actual = evaluate_trend_features(
        (*items, future),
        evaluation_time_ms=items[-1].close_time_ms,
        tick_size=Decimal("0.0001"),
    )
    assert actual == expected


def test_t1_spike_reversal_has_poor_quality() -> None:
    steps = [Decimal("0.001")] * 8 + [Decimal("0.20"), Decimal("-0.16")] + [Decimal("-0.01")] * 4
    result = evaluate(candles(evaluation_steps=steps)).window(15)
    assert result.single_candle_contribution > 1
    assert result.pullback_ratio > 1
    assert result.directional_efficiency < Decimal("0.5")


def test_t1_rvol_activity_and_unavailable_baseline() -> None:
    result = evaluate(candles()).window(5)
    assert result.rvol is not None and result.rvol > 1
    assert result.activity_ratio is not None and result.activity_ratio > 1
    zero = tuple(
        replace(item, quote_volume=Decimal(0), trade_count=0) if index < 60 else item
        for index, item in enumerate(candles())
    )
    unavailable = evaluate(zero).window(5)
    assert unavailable.rvol is None
    assert unavailable.activity_ratio is None
