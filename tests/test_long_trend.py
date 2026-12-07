from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from top_futures_notification_bot.long_trend import (
    LongTrendState,
    detect_long_trend,
    render_long_trend,
)
from top_futures_notification_bot.trend_features import MINUTE_MS, TrendCandle


def candles(changes: list[Decimal]) -> tuple[TrendCandle, ...]:
    result = []
    start = Decimal(100)
    for i, change in enumerate(changes):
        end = start + change
        opened = i * MINUTE_MS
        closed = opened + MINUTE_MS - 1
        result.append(TrendCandle(
            "TESTUSDT", opened, closed, start, max(start, end), min(start, end),
            end, Decimal(1000), 100, True, closed,
        ))
        start = end
    return tuple(result)


@pytest.mark.parametrize("direction", [1, -1])
def test_slow_trend_replays_once_and_uses_more_than_an_hour(direction: int) -> None:
    steps = [Decimal(direction) * (Decimal("-0.1") if i % 10 == 5 else Decimal("0.28"))
             for i in range(130)]
    history = candles(steps)
    state = LongTrendState()
    alerts = []
    for minute in range(10, 131, 10):
        as_of = minute * MINUTE_MS
        trend = detect_long_trend(history[:minute], as_of)
        if state.observe(trend, as_of=as_of, quiet=False) and trend is not None:
            state.sent = trend.direction
            alerts.append(minute)
            assert len(trend.candles) == minute > 60
            text = render_long_trend(trend, confirmed_ms=as_of, zone=ZoneInfo("Asia/Bangkok"))
            assert ("🟢" if direction == 1 else "🔴") in text
            assert text.startswith("<b>[TREND 1H+]") and "TESTUSDT" in text and "ICT" in text
    assert alerts == [100]


@pytest.mark.parametrize("steps", [
    [Decimal("0.10")] * 120,
    [Decimal(0)] * 60 + [Decimal(25), Decimal(-24)] + [Decimal(0)] * 58,
    [Decimal(0)] * 59 + [Decimal(25)] + [Decimal(0)] * 60,
    [Decimal("0.5")] * 80 + [Decimal(-2)] * 7 + [Decimal("0.5")] * 13,
])
def test_noise_below_threshold_spike_and_large_pullback(steps: list[Decimal]) -> None:
    history = candles(steps)
    if len(steps) == 100:
        assert detect_long_trend(history, 100 * MINUTE_MS) is None
    else:
        for minute in range(60, len(history) + 1, 10):
            assert detect_long_trend(history[:minute], minute * MINUTE_MS) is None


@pytest.mark.parametrize("pullback,expected", [("4", True), ("4.01", False)])
@pytest.mark.parametrize("direction", [1, -1])
def test_pullback_limit_is_one_fifth_of_net_move(
    pullback: str, expected: bool, direction: int
) -> None:
    drop = Decimal(pullback)
    steps = [Decimal("0.5")] * 40 + [-drop] + [drop] + [Decimal(0)] * 18
    history = candles([step * direction for step in steps])
    assert (detect_long_trend(history, 60 * MINUTE_MS) is not None) is expected
