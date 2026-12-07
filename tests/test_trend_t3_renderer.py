from __future__ import annotations

import math
from decimal import Decimal

import pytest

from tests.test_trend_t3_verifier import CLOSE, EVALUATION, HASH, START, candles
from top_futures_notification_bot.trend_alerting import render_trend_alert
from top_futures_notification_bot.trend_calibration import TrendScoreResult
from top_futures_notification_bot.trend_features import TrendDirection, evaluate_trend_features
from top_futures_notification_bot.trend_queue import TrendCandidate
from top_futures_notification_bot.trend_verifier import TrendExecutionEvidence, TrendVerification


def verification(
    direction: TrendDirection = TrendDirection.UP, last: float = 100.0, symbol: str = "ABCUSDT"
) -> TrendVerification:
    features = evaluate_trend_features(
        candles(), evaluation_time_ms=EVALUATION, tick_size=Decimal("0.01")
    )
    candidate = TrendCandidate(
        symbol, direction, EVALUATION, 1, 80, HASH, START + 74 * 60_000, CLOSE, True
    )
    score = TrendScoreResult(direction, 80, None, ())
    execution = TrendExecutionEvidence(
        last,
        100,
        99.99,
        100.01,
        2,
        100_000,
        123,
        0.0125,
        4,
        EVALUATION + 3_600_000,
    )
    return TrendVerification(candidate, features, score, execution, EVALUATION)


@pytest.mark.parametrize(
    "direction,label", [(TrendDirection.UP, "TĂNG"), (TrendDirection.DOWN, "GIẢM")]
)
def test_renderer_golden_direction_and_required_fields(
    direction: TrendDirection, label: str
) -> None:
    text = render_trend_alert(verification(direction))[0]
    assert label in text
    for field in (
        "[TREND NGẮN]",
        "ALTCOIN",
        "5m/10m/15m",
        "RVOL",
        "Activity",
        "Funding +0.0125% / 4h",
        "Spread 2.00 bps",
        "NEW · confirmed",
        "ICT",
        "không phải khuyến nghị giao dịch",
    ):
        assert field in text
    words = set(text.upper().split())
    assert not words.intersection({"LONG", "SHORT", "BUY", "SELL"})


def test_renderer_rejects_symbol_injection_nonfinite_and_oversize() -> None:
    with pytest.raises(ValueError, match="symbol"):
        render_trend_alert(verification(symbol="ABC<USDT"))
    with pytest.raises(ValueError, match="finite"):
        render_trend_alert(verification(last=math.nan))
    with pytest.raises(ValueError, match="too long"):
        render_trend_alert(verification(symbol="A" * 4100))
