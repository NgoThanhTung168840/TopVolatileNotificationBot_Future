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
    _quality,
    _structure,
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


def test_t1_tick_floor_is_computed_from_each_window_c0() -> None:
    result = evaluate(candles(), tick="1")
    floors = [result.window(size).tick_floor for size in (5, 10, 15)]
    assert floors[0] < floors[1] < floors[2]
    for size in (5, 10, 15):
        window = result.window(size)
        assert window.sigma_1m == window.tick_floor


def test_t1_geometric_ols_has_hand_oracle_beta_and_fit() -> None:
    result = evaluate(candles(evaluation_steps=[Decimal("0.01")] * 14))
    expected_beta = math.log(1.01)
    for window in result.windows:
        assert window.beta == pytest.approx(expected_beta, abs=1e-12)
        assert window.r_squared == pytest.approx(1.0, abs=1e-12)
        assert window.projected_move == pytest.approx(
            math.expm1(expected_beta * (window.minutes - 1)), abs=1e-12
        )


@pytest.mark.parametrize("field", ["open", "high", "low", "close", "quote_volume"])
@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_t1_rejects_nonfinite_market_decimals(field: str, value: Decimal) -> None:
    items = candles()
    broken = (*items[:-1], replace(items[-1], **{field: value}))  # type: ignore[arg-type]
    with pytest.raises(TrendFeatureError) as caught:
        evaluate(broken)
    assert caught.value.reason is TrendFeatureReason.INVALID_OHLC


@pytest.mark.parametrize("tick", ["NaN", "Infinity", "-Infinity"])
def test_t1_rejects_nonfinite_tick_size(tick: str) -> None:
    with pytest.raises(ValueError, match="tick_size"):
        evaluate(candles(), tick=tick)


@pytest.mark.parametrize("field", ["open_time_ms", "close_time_ms", "source_event_time_ms"])
def test_t1_rejects_boolean_timestamps(field: str) -> None:
    items = candles()
    broken = (*items[:-1], replace(items[-1], **{field: True}))  # type: ignore[arg-type]
    with pytest.raises(TrendFeatureError) as caught:
        evaluate_trend_features(
            broken,
            evaluation_time_ms=items[-1].close_time_ms,
            tick_size=Decimal("0.0001"),
        )
    assert caught.value.reason is TrendFeatureReason.OPEN_OR_FUTURE_CANDLE


def test_t1_rejects_boolean_evaluation_time() -> None:
    with pytest.raises(ValueError, match="evaluation_time_ms"):
        evaluate_trend_features(candles(), evaluation_time_ms=True, tick_size=Decimal("0.01"))


@pytest.mark.parametrize("value", [True, "12", 1.5])
def test_t1_rejects_invalid_trade_count_types(value: object) -> None:
    items = candles()
    broken = (*items[:-1], replace(items[-1], trade_count=value))  # type: ignore[arg-type]
    with pytest.raises(TrendFeatureError) as caught:
        evaluate(broken)
    assert caught.value.reason is TrendFeatureReason.INVALID_OHLC


def test_t1_down_structure_equality_and_ties() -> None:
    steps = [Decimal("-0.01"), Decimal(0), Decimal("-0.01")] * 4 + [Decimal("-0.01")] * 2
    result = evaluate(candles(evaluation_steps=steps)).window(15)
    assert result.direction is TrendDirection.DOWN
    assert result.progressive_close_ratio == Decimal(10) / Decimal(14)
    assert Decimal(0) <= result.structure <= Decimal(1)

    base = candles()[-3:]
    explicit = tuple(
        replace(
            candle,
            high=Decimal(110),
            low=Decimal(100 - index),
            open=Decimal(105 - index),
            close=Decimal(104 - index),
        )
        for index, candle in enumerate(base)
    )
    assert _structure(explicit, TrendDirection.DOWN) == 1


def test_t1_pullback_and_contribution_hand_oracle() -> None:
    contribution, pullback = _quality([Decimal(100), Decimal(110), Decimal(105)], TrendDirection.UP)
    assert contribution == 2
    assert pullback == 1
