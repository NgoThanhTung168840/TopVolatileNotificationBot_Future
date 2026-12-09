from dataclasses import replace
from decimal import Decimal

import pytest

from top_futures_notification_bot.binance_http import BatchDeadline
from top_futures_notification_bot.breakout_alert import BreakoutAlerts, detect_breakout
from top_futures_notification_bot.telegram import DeliveryResult
from top_futures_notification_bot.trend_features import MINUTE_MS, TrendCandle


def sample(close: str, *, floor: str = "100", ceiling: str = "100") -> tuple[TrendCandle, ...]:
    price = Decimal("100")
    return tuple(
        TrendCandle(
            "TESTUSDT", i * MINUTE_MS, (i + 1) * MINUTE_MS - 1,
            price, Decimal(ceiling), Decimal(floor),
            Decimal(close) if i == 45 else price,
            Decimal(100), 10, True, (i + 1) * MINUTE_MS - 1,
        )
        for i in range(46)
    )


@pytest.mark.parametrize(("close", "expected"), [
    ("103", None), ("103.01", "UP"), ("97", None), ("96.99", "DOWN"),
])
def test_strict_three_percent_on_first_close(close: str, expected: str | None) -> None:
    result = detect_breakout(sample(close), 46 * MINUTE_MS)
    assert (result[0] if result else None) == expected


def test_requires_narrow_contiguous_range_and_current_close() -> None:
    assert detect_breakout(sample("110", ceiling="106"), 46 * MINUTE_MS) is None
    history = sample("104")
    assert detect_breakout(history[1:], 46 * MINUTE_MS) is None
    assert detect_breakout(history, 47 * MINUTE_MS) is None


@pytest.mark.parametrize(("close", "high", "expected"), [
    ("100", "105", "[BIẾN ĐỘNG 1M]"),
    ("105", "105", "[BIẾN ĐỘNG 1M] [PHÁ VÙNG]"),
    ("102", "104.99", None),
])
def test_volatility_and_breakout_share_one_message(
    close: str, high: str, expected: str | None
) -> None:
    messages: list[str] = []

    class Delivery:
        async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
            messages.extend(parts)
            return DeliveryResult(True, 1, 1)

    history = sample(close)
    task = BreakoutAlerts(Delivery()).evaluate(
        (*history[:-1], replace(history[-1], high=Decimal(high))), 46 * MINUTE_MS
    )
    with pytest.raises(StopIteration):
        task.send(None)
    assert len(messages) == int(expected is not None)
    if expected is not None:
        assert expected in messages[0]


def test_cooldown_per_coin_and_new_breakout_bypass() -> None:
    messages: list[str] = []

    class Delivery:
        async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
            messages.extend(parts)
            return DeliveryResult(True, 1, 1)

    bot = BreakoutAlerts(Delivery())
    def replay(history: tuple[TrendCandle, ...], minutes: int) -> None:
        offset = minutes * MINUTE_MS
        shifted = tuple(replace(
            c, open_time_ms=c.open_time_ms + offset, close_time_ms=c.close_time_ms + offset
        ) for c in history)
        with pytest.raises(StopIteration):
            bot.evaluate(shifted, (46 + minutes) * MINUTE_MS).send(None)

    history = sample("100")
    big = replace(history[-1], high=Decimal("105"))
    replay((big,), 0)
    replay((big,), 1)
    replay((replace(big, symbol="OTHERUSDT"),), 1)
    assert len(messages) == 2
    replay((*history[:-1], replace(big, close=Decimal("105"))), 2)
    assert len(messages) == 3 and "[BIẾN ĐỘNG 1M] [PHÁ VÙNG]" in messages[-1]
    replay((big,), 6)
    replay((big,), 7)
    assert len(messages) == 4
