"""Pure candle metric calculations and Wave-3 quality gates."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from .domain import ReasonCode
from .klines import KLINE_COUNT, Candle

HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class CandleMetrics:
    swing_1m: Decimal
    swing_5m: Decimal
    swing_15m: Decimal
    return_5m: Decimal
    position_5m: Decimal
    volume_5m: Decimal
    rvol: Decimal
    trade_count_5m: int
    activity_ratio: Decimal
    last_price: Decimal


class MetricError(ValueError):
    def __init__(self, reason: ReasonCode, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def calculate_candle_metrics(candles: tuple[Candle, ...]) -> CandleMetrics:
    if len(candles) != KLINE_COUNT:
        raise MetricError(ReasonCode.INSUFFICIENT_CANDLE_HISTORY, "65 candles required")
    current = candles[-5:]
    baseline = candles[:60]
    baseline_volumes = [_sum_volume(baseline[index : index + 5]) for index in range(0, 60, 5)]
    baseline_trades = [_sum_trades(baseline[index : index + 5]) for index in range(0, 60, 5)]
    median_volume = median(baseline_volumes)
    median_trades = median(baseline_trades)
    if median_volume <= 0 or median_trades <= 0:
        raise MetricError(ReasonCode.INVALID_BASELINE, "baseline medians must be positive")
    high_5m = max(candle.high for candle in current)
    low_5m = min(candle.low for candle in current)
    close = current[-1].close
    if high_5m == low_5m:
        raise MetricError(ReasonCode.INVALID_POSITION, "5m high and low must differ")
    position = (close - low_5m) / (high_5m - low_5m) * HUNDRED
    return CandleMetrics(
        swing_1m=_swing(candles[-1:]),
        swing_5m=_swing(current),
        swing_15m=_swing(candles[-15:]),
        return_5m=(close - current[0].open) / current[0].open * HUNDRED,
        position_5m=position,
        volume_5m=_sum_volume(current),
        rvol=_sum_volume(current) / median_volume,
        trade_count_5m=_sum_trades(current),
        activity_ratio=Decimal(_sum_trades(current)) / Decimal(median_trades),
        last_price=close,
    )


def liquidity_gate(
    metrics: CandleMetrics, *, minimum_volume_5m: Decimal, minimum_trade_count_5m: int
) -> ReasonCode | None:
    if metrics.volume_5m < minimum_volume_5m:
        return ReasonCode.LOW_5M_QUOTE_VOLUME
    if metrics.trade_count_5m < minimum_trade_count_5m:
        return ReasonCode.LOW_5M_TRADE_COUNT
    return None


def kline_coverage_passes(
    *, successful: int, attempted: int, minimum: Decimal = Decimal("0.90")
) -> bool:
    if attempted <= 0 or successful < 0 or successful > attempted:
        raise ValueError("invalid kline coverage counts")
    return Decimal(successful) / Decimal(attempted) >= minimum


def _swing(candles: tuple[Candle, ...]) -> Decimal:
    low = min(candle.low for candle in candles)
    if low <= 0:
        raise MetricError(ReasonCode.INVALID_LOW, "swing low must be positive")
    return (max(candle.high for candle in candles) - low) / low * HUNDRED


def _sum_volume(candles: tuple[Candle, ...]) -> Decimal:
    return sum((candle.quote_volume for candle in candles), Decimal("0"))


def _sum_trades(candles: tuple[Candle, ...]) -> int:
    return sum(candle.trade_count for candle in candles)
