"""Causal long-trend evaluation and once-per-episode Telegram delivery."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from .binance_http import BatchDeadline
from .orchestration import DeliveryPort
from .trend_features import MINUTE_MS, TrendCandle

SCAN_MS = 10 * MINUTE_MS
HISTORY_MINUTES = 360
Direction = Literal[1, -1]


@dataclass(frozen=True, slots=True)
class LongTrend:
    candles: tuple[TrendCandle, ...]
    direction: Direction
    pullback: Decimal


def detect_long_trend(candles: tuple[TrendCandle, ...], as_of: int) -> LongTrend | None:
    if len(candles) < 60 or candles[-1].close_time_ms != as_of - 1:
        return None
    for size in range(min(len(candles), HISTORY_MINUTES) // 5 * 5, 59, -5):
        window = candles[-size:]
        start, end = window[0].open, window[-1].close
        if start <= 0 or abs(end - start) < start * Decimal("0.20"):
            continue
        if any(
            not candle.is_closed or candle.open_time_ms != as_of - (size - i) * MINUTE_MS
            for i, candle in enumerate(window)
        ):
            continue
        direction: Direction = 1 if end > start else -1
        aligned = sum(
            direction * (window[i + 4].close - window[i].open) > 0
            for i in range(0, size, 5)
        )
        if aligned * 3 < (size // 5) * 2:
            continue
        displacement = abs(end - start)
        peak = direction * start
        retracement = Decimal(0)
        previous = start
        for candle in window:
            signed = direction * candle.close
            peak = max(peak, signed)
            retracement = max(retracement, peak - signed)
            if direction * (candle.close - previous) > displacement * Decimal("0.40"):
                break
            previous = candle.close
        else:
            if retracement <= displacement * Decimal("0.20"):
                return LongTrend(window, direction, retracement / displacement)
    return None


def render_long_trend(trend: LongTrend, *, confirmed_ms: int, zone: ZoneInfo) -> str:
    first, last = trend.candles[0], trend.candles[-1]
    label, icon = ("TĂNG", "🟢") if trend.direction == 1 else ("GIẢM", "🔴")

    def local(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, zone)

    start, end = local(first.open_time_ms), local(last.close_time_ms + 1)
    time_range = f"{start:%Hh%M}-{end:%Hh%M}"
    if start.date() != end.date():
        time_range = f"{start:%d/%m %Hh%M}-{end:%d/%m %Hh%M}"
    change = (last.close / first.open - 1) * 100
    confirmed = local(confirmed_ms)
    zone_label = "ICT" if zone.key == "Asia/Bangkok" else confirmed.strftime("%Z")
    return (
        f"<b>[TREND 1H+] {icon} XU HƯỚNG {label} · {first.symbol}</b>\n"
        f"{label} từ {time_range} · <b>{change:+.2f}%</b>\n"
        f"Pullback lớn nhất <b>{trend.pullback:.0%}</b>\n"
        f"{label.title()} từ <b>{first.open:f} - {last.close:f}</b>"
        f" · Xác nhận <b>{confirmed:%H:%M} {zone_label}</b>"
    )


@dataclass(slots=True)
class LongTrendState:
    pending: Direction | None = None
    sent: Direction | None = None
    last_scan: int = -1

    def observe(self, trend: LongTrend | None, *, as_of: int, quiet: bool) -> bool:
        if as_of <= self.last_scan:
            return False
        consecutive = as_of - self.last_scan == SCAN_MS
        self.last_scan = as_of
        if quiet:
            self.sent = None
        direction = None if trend is None else trend.direction
        confirmed = (
            direction is not None and direction != self.sent
            and direction == self.pending and consecutive
        )
        self.pending = direction
        return confirmed


class LongTrendAlerts:
    def __init__(self, delivery: DeliveryPort, *, timezone: str) -> None:
        self.delivery = delivery
        self.zone = ZoneInfo(timezone)
        self.states: dict[str, LongTrendState] = {}

    async def evaluate(self, candles: tuple[TrendCandle, ...], as_of: int) -> None:
        if len(candles) < 60 or as_of % SCAN_MS:
            return
        trend = detect_long_trend(candles, as_of)
        last = candles[-1]
        recent = candles[-70:]
        quiet = (
            trend is None and len(recent) == 70 and last.close_time_ms == as_of - 1
            and all(c.open_time_ms == as_of - (70 - i) * MINUTE_MS
                    for i, c in enumerate(recent))
            and all(
                recent[i].open > 0
                and abs(recent[i + 59].close - recent[i].open) < recent[i].open * Decimal("0.15")
                for i in range(11)
            )
        )
        state = self.states.setdefault(last.symbol, LongTrendState())
        if state.observe(trend, as_of=as_of, quiet=quiet) and trend is not None:
            result = await self.delivery.send(
                (render_long_trend(trend, confirmed_ms=as_of, zone=self.zone),),
                deadline=BatchDeadline.after(12),
            )
            if result.success:
                state.sent = trend.direction
