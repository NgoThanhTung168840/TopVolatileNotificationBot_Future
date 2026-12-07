"""Replay reported misses against the production evaluator and lifecycle."""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx

from top_futures_notification_bot.trend_alerting import render_trend_alert
from top_futures_notification_bot.trend_features import evaluate_trend_features
from top_futures_notification_bot.trend_production import (
    FrozenTrendEvaluator,
    load_frozen_trend_artifact,
    trend_artifact_sha256,
)
from top_futures_notification_bot.trend_rest_scanner import _parse_klines
from top_futures_notification_bot.trend_state import (
    TrendLifecycleState,
    TrendPhase,
    advance_lifecycle,
)
from top_futures_notification_bot.trend_verifier import TrendExecutionEvidence, TrendVerification

ICT = timezone(timedelta(hours=7))
MINUTE = 60_000


def ms(value: str) -> int:
    return int(datetime.fromisoformat(f"2026-12-07T{value}:00+07:00").timestamp() * 1000)


def main() -> None:
    path = Path("config/trend-production-policy-v2.json")
    policy = load_frozen_trend_artifact(
        str(path), trend_artifact_sha256(json.loads(path.read_bytes()))
    )
    with httpx.Client(base_url="https://fapi.binance.com", timeout=20) as client:
        info = client.get("/fapi/v1/exchangeInfo").raise_for_status().json()
        specs = {row["symbol"]: row for row in info["symbols"]}
        for symbol, start, end, direction in (
            ("TAKEUSDT", "16:50", "17:20", "DOWN"),
            ("SAPIENUSDT", "14:30", "14:45", "UP"),
            ("MUSDT", "17:00", "20:15", "UP"),
            ("POWERUSDT", "17:38", "17:51", "DOWN"),
        ):
            lo, hi = ms(start) - 120 * MINUTE, ms(end) + 60 * MINUTE
            tick = next(f["tickSize"] for f in specs[symbol]["filters"]
                        if f["filterType"] == "PRICE_FILTER")
            response = client.get("/fapi/v1/klines", params={
                "symbol": symbol, "interval": "1m", "startTime": lo,
                "endTime": hi - 1, "limit": 1000,
            }).raise_for_status()
            candles = _parse_klines(symbol, response.json(), evaluation_time_ms=hi)
            assert tuple(c.open_time_ms for c in candles) == tuple(range(lo, hi, MINUTE))
            evaluator = FrozenTrendEvaluator(policy, tick_sizes={symbol: Decimal(tick)})
            state = TrendLifecycleState(symbol, generation=1)
            confirmed = []
            for index in range(74, len(candles)):
                at = candles[index].close_time_ms + 1
                if not ms(start) <= at <= ms(end):
                    continue
                signal = evaluator(candles[index - 74:index + 1], 1)
                if signal is None:
                    continue
                projected = advance_lifecycle(state, signal.evidence, policy.lifecycle)
                if state.phase is TrendPhase.FORMING and projected.phase in (
                    TrendPhase.CONFIRMED_UP, TrendPhase.CONFIRMED_DOWN,
                ):
                    features = evaluate_trend_features(
                        candles[index - 74:index + 1], evaluation_time_ms=at,
                        tick_size=Decimal(tick),
                    )
                    price = float(candles[index].close)
                    execution = TrendExecutionEvidence(price, price, price, price, 0, 1e6, 0)
                    score = evaluator.score(features, execution)
                    assert score.score == signal.candidate.score
                    message, = render_trend_alert(
                        TrendVerification(signal.candidate, features, score, execution, at)
                    )
                    assert symbol in message
                    confirmed.append((datetime.fromtimestamp(at / 1000, ICT).strftime("%H:%M"),
                                      signal.evidence.direction.value))
                state = projected
            print(symbol, len(candles), confirmed, flush=True)
            assert len(confirmed) == 1 and confirmed[0][1] == direction


if __name__ == "__main__":
    main()
