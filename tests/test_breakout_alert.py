from decimal import Decimal

import pytest

from top_futures_notification_bot.breakout_alert import detect_breakout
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
