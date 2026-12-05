from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from scripts.evaluate_owner_trend_references import (
    _direction,
    _qualifying_window,
    _timestamp,
)

from top_futures_notification_bot.trend_features import TrendDirection


def _window(minutes: int, direction: TrendDirection, *, strength: float = 4.0) -> object:
    return SimpleNamespace(
        minutes=minutes,
        direction=direction,
        return_vol_strength=strength,
        directional_efficiency=Decimal("0.70"),
        progressive_close_ratio=Decimal("0.75"),
        r_squared=0.80,
        structure=Decimal("0.70"),
    )


class Features:
    def __init__(self, windows: list[object]) -> None:
        self._windows = {item.minutes: item for item in windows}  # type: ignore[attr-defined]

    def window(self, minutes: int) -> object:
        return self._windows[minutes]


def test_owner_timestamp_requires_timezone_and_preserves_instant() -> None:
    assert _timestamp("2026-12-05T19:27:00+07:00") == _timestamp("2026-12-05T12:27:00Z")
    with pytest.raises(ValueError, match="timezone"):
        _timestamp("2026-12-05T19:27:00")


def test_owner_direction_is_strict() -> None:
    assert _direction("UP") is TrendDirection.UP
    with pytest.raises(ValueError):
        _direction("NEUTRAL")


def test_multi_window_policy_is_causal_and_prefers_shortest_qualifier() -> None:
    features = Features(
        [
            _window(5, TrendDirection.UP),
            _window(10, TrendDirection.UP),
            _window(15, TrendDirection.UP),
        ]
    )
    assert _qualifying_window(features, TrendDirection.UP, elapsed_minutes=3) is None
    assert _qualifying_window(features, TrendDirection.UP, elapsed_minutes=4) == 5


def test_confirmation_window_vetoes_opposite_direction() -> None:
    features = Features(
        [
            _window(5, TrendDirection.UP),
            _window(10, TrendDirection.DOWN),
            _window(15, TrendDirection.DOWN, strength=1.0),
        ]
    )
    assert _qualifying_window(features, TrendDirection.UP, elapsed_minutes=14) is None
