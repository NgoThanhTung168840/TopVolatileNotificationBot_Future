"""Detect a closed one-minute candle more than 3% beyond a narrow range."""

from decimal import Decimal

from .binance_http import BatchDeadline
from .orchestration import DeliveryPort
from .trend_features import MINUTE_MS, TrendCandle

RANGE_MINUTES = 45
MAX_RANGE_WIDTH = Decimal("0.04")
BREAKOUT_DISTANCE = Decimal("0.03")


def detect_breakout(
    candles: tuple[TrendCandle, ...], as_of: int
) -> tuple[str, Decimal, Decimal, Decimal] | None:
    window = candles[-(RANGE_MINUTES + 1):]
    if len(window) != RANGE_MINUTES + 1 or any(
        not c.is_closed
        or c.open_time_ms != as_of - (len(window) - i) * MINUTE_MS
        or c.close_time_ms != c.open_time_ms + MINUTE_MS - 1
        for i, c in enumerate(window)
    ):
        return None
    prior, latest = window[:-1], window[-1]
    floor, ceiling = min(c.low for c in prior), max(c.high for c in prior)
    if floor <= 0 or ceiling < floor or (ceiling - floor) > floor * MAX_RANGE_WIDTH:
        return None
    if latest.close > ceiling * (1 + BREAKOUT_DISTANCE):
        return "UP", floor, ceiling, latest.close / ceiling - 1
    if latest.close < floor * (1 - BREAKOUT_DISTANCE):
        return "DOWN", floor, ceiling, latest.close / floor - 1
    return None


class BreakoutAlerts:
    def __init__(self, delivery: DeliveryPort) -> None:
        self.delivery = delivery
        self.active: dict[str, tuple[Decimal, Decimal, int]] = {}

    async def evaluate(self, candles: tuple[TrendCandle, ...], as_of: int) -> None:
        if not candles or candles[-1].close_time_ms != as_of - 1:
            return
        latest = candles[-1]
        previous_band = self.active.get(latest.symbol)
        if previous_band is not None and as_of - previous_band[2] < 60 * MINUTE_MS:
            if previous_band[0] <= latest.close <= previous_band[1]:
                self.active.pop(latest.symbol)
            return
        breakout = detect_breakout(candles, as_of)
        if breakout is None:
            return
        direction, floor, ceiling, distance = breakout
        icon, title = ("🟢", "PHÁ VÙNG TĂNG") if direction == "UP" else ("🔴", "PHÁ VÙNG GIẢM")
        message = (
            f"<b>[PHÁ VÙNG] {icon} {latest.symbol} · {title}</b>\n"
            f"Tích lũy {RANGE_MINUTES}m · Vùng {floor:f} - {ceiling:f}\n"
            f"Giá đóng <b>{latest.close:f}</b> · Cách mép vùng <b>{distance:+.2%}</b>"
        )
        result = await self.delivery.send((message,), deadline=BatchDeadline.after(12))
        if result.success or result.ambiguous_timeout:
            self.active[latest.symbol] = (floor, ceiling, as_of)
