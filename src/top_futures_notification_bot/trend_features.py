"""Pure short-term trend feature extraction from closed one-minute candles."""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise

MINUTE_MS = 60_000
WARMUP_CANDLES = 75
BASELINE_CANDLES = 60
WINDOW_SIZES = (5, 10, 15)
MAD_SCALE = 1.4826


class TrendDirection(StrEnum):
    UP = "UP"
    DOWN = "DOWN"
    NEUTRAL = "NEUTRAL"


class TrendFeatureReason(StrEnum):
    INSUFFICIENT_WARMUP = "TREND_INSUFFICIENT_WARMUP"
    CANDLE_GAP = "TREND_CANDLE_GAP"
    DUPLICATE_CANDLE = "TREND_DUPLICATE_CANDLE"
    OPEN_OR_FUTURE_CANDLE = "TREND_OPEN_OR_FUTURE_CANDLE"
    INVALID_OHLC = "TREND_INVALID_OHLC"
    BASELINE_UNAVAILABLE = "TREND_BASELINE_UNAVAILABLE"


class TrendFeatureError(ValueError):
    def __init__(self, reason: TrendFeatureReason, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class TrendCandle:
    symbol: str
    open_time_ms: int
    close_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    quote_volume: Decimal
    trade_count: int
    is_closed: bool
    source_event_time_ms: int


@dataclass(frozen=True, slots=True)
class TrendWindowFeatures:
    minutes: int
    direction: TrendDirection
    net_log_return: float
    beta: float
    r_squared: float
    projected_move: float
    sigma_1m: float
    tick_floor: float
    slope_strength: float
    return_vol_strength: float
    directional_efficiency: Decimal
    progressive_close_ratio: Decimal
    structure: Decimal
    pullback_ratio: Decimal
    single_candle_contribution: Decimal
    max_upper_wick_ratio: Decimal
    max_lower_wick_ratio: Decimal
    rvol: Decimal | None
    activity_ratio: Decimal | None


@dataclass(frozen=True, slots=True)
class TrendFeatureEvaluation:
    symbol: str
    evaluation_time_ms: int
    final_open_time_ms: int
    raw_sigma_1m: float
    windows: tuple[TrendWindowFeatures, ...]
    closed_candles: tuple[TrendCandle, ...] = ()
    tick_size: Decimal | None = None

    def window(self, minutes: int) -> TrendWindowFeatures:
        for item in self.windows:
            if item.minutes == minutes:
                return item
        raise KeyError(minutes)


def evaluate_trend_features(
    candles: Sequence[TrendCandle], *, evaluation_time_ms: int, tick_size: Decimal
) -> TrendFeatureEvaluation:
    """Evaluate the latest causal 75-candle slice without thresholds or state."""

    if not isinstance(evaluation_time_ms, int) or isinstance(evaluation_time_ms, bool):
        raise ValueError("evaluation_time_ms must be an integer")
    if not tick_size.is_finite() or tick_size <= 0:
        raise ValueError("tick_size must be positive")
    eligible_items: list[TrendCandle] = []
    for candle in candles:
        if not isinstance(candle.close_time_ms, int) or isinstance(candle.close_time_ms, bool):
            raise TrendFeatureError(
                TrendFeatureReason.OPEN_OR_FUTURE_CANDLE, "close time must be an integer"
            )
        if candle.close_time_ms <= evaluation_time_ms:
            eligible_items.append(candle)
    eligible = tuple(eligible_items)
    if len(eligible) < WARMUP_CANDLES:
        raise TrendFeatureError(
            TrendFeatureReason.INSUFFICIENT_WARMUP, "at least 75 closed candles are required"
        )
    selected = eligible[-WARMUP_CANDLES:]
    _validate_series(selected, evaluation_time_ms=evaluation_time_ms)
    baseline, evaluation = selected[:BASELINE_CANDLES], selected[BASELINE_CANDLES:]
    baseline_returns = [
        _log_price(current.close) - _log_price(previous.close)
        for previous, current in pairwise(baseline)
    ]
    if len(baseline_returns) != 59:
        raise TrendFeatureError(
            TrendFeatureReason.BASELINE_UNAVAILABLE, "baseline must yield exactly 59 returns"
        )
    center = statistics.median(baseline_returns)
    mad = statistics.median(abs(item - center) for item in baseline_returns)
    raw_sigma = MAD_SCALE * mad
    if not math.isfinite(raw_sigma) or raw_sigma < 0:
        raise TrendFeatureError(
            TrendFeatureReason.BASELINE_UNAVAILABLE, "volatility baseline is unavailable"
        )
    windows = tuple(
        _window_features(evaluation[-size:], baseline, raw_sigma=raw_sigma, tick_size=tick_size)
        for size in WINDOW_SIZES
    )
    return TrendFeatureEvaluation(
        symbol=selected[0].symbol,
        evaluation_time_ms=evaluation_time_ms,
        final_open_time_ms=selected[-1].open_time_ms,
        raw_sigma_1m=raw_sigma,
        windows=windows,
        closed_candles=selected,
        tick_size=tick_size,
    )


def _validate_series(candles: Sequence[TrendCandle], *, evaluation_time_ms: int) -> None:
    symbols = {candle.symbol for candle in candles}
    if len(symbols) != 1 or not next(iter(symbols), "").isupper():
        raise TrendFeatureError(TrendFeatureReason.INVALID_OHLC, "one uppercase symbol is required")
    opens = [candle.open_time_ms for candle in candles]
    if len(opens) != len(set(opens)):
        raise TrendFeatureError(TrendFeatureReason.DUPLICATE_CANDLE, "duplicate open time")
    for candle in candles:
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in (
                candle.open_time_ms,
                candle.close_time_ms,
                candle.source_event_time_ms,
            )
        ):
            raise TrendFeatureError(
                TrendFeatureReason.OPEN_OR_FUTURE_CANDLE, "timestamps must be integers"
            )
        if (
            candle.open_time_ms % MINUTE_MS != 0
            or candle.close_time_ms != candle.open_time_ms + MINUTE_MS - 1
        ):
            raise TrendFeatureError(TrendFeatureReason.CANDLE_GAP, "invalid minute alignment")
        if (
            not candle.is_closed
            or candle.close_time_ms > evaluation_time_ms
            or candle.source_event_time_ms > evaluation_time_ms
        ):
            raise TrendFeatureError(
                TrendFeatureReason.OPEN_OR_FUTURE_CANDLE, "open or future candle"
            )
        if (
            not all(
                value.is_finite()
                for value in (
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.quote_volume,
                )
            )
            or min(candle.open, candle.high, candle.low, candle.close) <= 0
            or candle.high < max(candle.open, candle.close, candle.low)
            or candle.low > min(candle.open, candle.close, candle.high)
            or candle.quote_volume < 0
            or not isinstance(candle.trade_count, int)
            or isinstance(candle.trade_count, bool)
            or candle.trade_count < 0
        ):
            raise TrendFeatureError(TrendFeatureReason.INVALID_OHLC, "invalid candle values")
    for previous, current in pairwise(candles):
        if current.open_time_ms - previous.open_time_ms != MINUTE_MS:
            raise TrendFeatureError(TrendFeatureReason.CANDLE_GAP, "candle series has a gap")


def _window_features(
    window: Sequence[TrendCandle],
    baseline: Sequence[TrendCandle],
    *,
    raw_sigma: float,
    tick_size: Decimal,
) -> TrendWindowFeatures:
    size = len(window)
    closes = [candle.close for candle in window]
    logs = [_log_price(value) for value in closes]
    net_log_return = logs[-1] - logs[0]
    direction = (
        TrendDirection.UP
        if net_log_return > 0
        else TrendDirection.DOWN
        if net_log_return < 0
        else TrendDirection.NEUTRAL
    )
    beta, r_squared = _ols(logs)
    try:
        projected_move = math.expm1(abs(beta) * (size - 1))
    except OverflowError as exc:
        raise TrendFeatureError(
            TrendFeatureReason.INVALID_OHLC, "projected move overflowed"
        ) from exc
    tick_floor = float(tick_size / closes[0])
    sigma = max(raw_sigma, tick_floor)
    if not math.isfinite(sigma) or sigma <= 0:
        raise TrendFeatureError(
            TrendFeatureReason.BASELINE_UNAVAILABLE, "window volatility baseline is unavailable"
        )
    denominator = sigma * math.sqrt(size - 1)
    slope_strength = projected_move / denominator
    return_strength = abs(net_log_return) / denominator
    if not all(
        math.isfinite(value)
        for value in (
            net_log_return,
            beta,
            r_squared,
            projected_move,
            slope_strength,
            return_strength,
        )
    ):
        raise TrendFeatureError(TrendFeatureReason.INVALID_OHLC, "non-finite float feature")
    steps = [current - previous for previous, current in pairwise(closes)]
    path = sum((abs(item) for item in steps), Decimal(0))
    net_move = abs(closes[-1] - closes[0])
    efficiency = net_move / path if path else Decimal(0)
    progressive = _progressive_ratio(steps, direction)
    structure = _structure(window, direction)
    contribution, pullback = _quality(closes, direction)
    upper_wick, lower_wick = _wick_ratios(window)
    rvol = _relative_block_metric(
        [candle.quote_volume for candle in window],
        [candle.quote_volume for candle in baseline],
        size,
    )
    activity = _relative_block_metric(
        [Decimal(candle.trade_count) for candle in window],
        [Decimal(candle.trade_count) for candle in baseline],
        size,
    )
    return TrendWindowFeatures(
        minutes=size,
        direction=direction,
        net_log_return=net_log_return,
        beta=beta,
        r_squared=r_squared,
        projected_move=projected_move,
        sigma_1m=sigma,
        tick_floor=tick_floor,
        slope_strength=slope_strength,
        return_vol_strength=return_strength,
        directional_efficiency=efficiency,
        progressive_close_ratio=progressive,
        structure=structure,
        pullback_ratio=pullback,
        single_candle_contribution=contribution,
        max_upper_wick_ratio=upper_wick,
        max_lower_wick_ratio=lower_wick,
        rvol=rvol,
        activity_ratio=activity,
    )


def _log_price(value: Decimal) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise TrendFeatureError(TrendFeatureReason.INVALID_OHLC, "price is not float-finite")
    result = math.log(numeric)
    if not math.isfinite(result):
        raise TrendFeatureError(TrendFeatureReason.INVALID_OHLC, "log price is not finite")
    return result


def _ols(values: Sequence[float]) -> tuple[float, float]:
    size = len(values)
    x_mean = (size - 1) / 2
    y_mean = sum(values) / size
    denominator = sum((index - x_mean) ** 2 for index in range(size))
    beta = sum((index - x_mean) * (value - y_mean) for index, value in enumerate(values))
    beta /= denominator
    alpha = y_mean - beta * x_mean
    sse = sum((value - (alpha + beta * index)) ** 2 for index, value in enumerate(values))
    sst = sum((value - y_mean) ** 2 for value in values)
    r_squared = 0.0 if sst == 0 else max(0.0, min(1.0, 1 - sse / sst))
    return beta, r_squared


def _progressive_ratio(steps: Sequence[Decimal], direction: TrendDirection) -> Decimal:
    if direction is TrendDirection.NEUTRAL:
        return Decimal(0)
    matches = sum(
        1
        for item in steps
        if (direction is TrendDirection.UP and item > 0)
        or (direction is TrendDirection.DOWN and item < 0)
    )
    return Decimal(matches) / Decimal(len(steps))


def _structure(window: Sequence[TrendCandle], direction: TrendDirection) -> Decimal:
    if direction is TrendDirection.NEUTRAL:
        return Decimal(0)
    high_matches = low_matches = 0
    for previous, current in pairwise(window):
        if direction is TrendDirection.UP:
            high_matches += current.high > previous.high
            low_matches += current.low >= previous.low
        else:
            high_matches += current.high <= previous.high
            low_matches += current.low < previous.low
    count = Decimal(len(window) - 1)
    return (Decimal(high_matches) / count + Decimal(low_matches) / count) / 2


def _quality(closes: Sequence[Decimal], direction: TrendDirection) -> tuple[Decimal, Decimal]:
    net = abs(closes[-1] - closes[0])
    if net == 0 or direction is TrendDirection.NEUTRAL:
        infinity = Decimal("Infinity")
        return infinity, infinity
    steps = [current - previous for previous, current in pairwise(closes)]
    directional = steps if direction is TrendDirection.UP else [-item for item in steps]
    contribution = max(max(directional), Decimal(0)) / net
    adverse = Decimal(0)
    running = closes[0]
    for close in closes[1:]:
        if direction is TrendDirection.UP:
            running = max(running, close)
            adverse = max(adverse, running - close)
        else:
            running = min(running, close)
            adverse = max(adverse, close - running)
    return contribution, adverse / net


def _wick_ratios(window: Sequence[TrendCandle]) -> tuple[Decimal, Decimal]:
    upper = lower = Decimal(0)
    for candle in window:
        candle_range = candle.high - candle.low
        if candle_range == 0:
            continue
        upper = max(upper, (candle.high - max(candle.open, candle.close)) / candle_range)
        lower = max(lower, (min(candle.open, candle.close) - candle.low) / candle_range)
    return upper, lower


def _relative_block_metric(
    current: Sequence[Decimal], baseline: Sequence[Decimal], block_size: int
) -> Decimal | None:
    blocks = [
        sum(baseline[offset : offset + block_size], Decimal(0))
        for offset in range(0, len(baseline), block_size)
    ]
    median = statistics.median(blocks)
    if median <= 0:
        return None
    return sum(current, Decimal(0)) / median
