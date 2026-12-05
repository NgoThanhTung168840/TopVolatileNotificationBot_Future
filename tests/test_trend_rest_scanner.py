from decimal import Decimal

import pytest

from top_futures_notification_bot.trend_rest_scanner import _parse_klines


def test_parse_klines_accepts_only_closed_rows_before_evaluation() -> None:
    row = [
        1_800_000_000_000,
        "1",
        "1.2",
        "0.9",
        "1.1",
        "100",
        1_800_000_059_999,
        "110",
        12,
    ]

    candles = _parse_klines("ABCUSDT", [row], evaluation_time_ms=1_800_000_060_000)

    assert len(candles) == 1
    assert candles[0].close == Decimal("1.1")
    assert candles[0].trade_count == 12


def test_parse_klines_rejects_malformed_rows() -> None:
    with pytest.raises(ValueError, match="row is invalid"):
        _parse_klines("ABCUSDT", [[1, "bad"]], evaluation_time_ms=100)
