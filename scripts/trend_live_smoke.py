"""Read-only live smoke for the authenticated Trend Alert scorer."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from decimal import Decimal
from pathlib import Path

from top_futures_notification_bot.binance_http import BinanceHttpClient, HttpxTransport
from top_futures_notification_bot.rapid_alerting import ResourceArbiter
from top_futures_notification_bot.trend_production import (
    FrozenTrendEvaluator,
    load_frozen_trend_artifact,
    trend_artifact_sha256,
)
from top_futures_notification_bot.trend_rest_scanner import TrendMarketData
from top_futures_notification_bot.weight import RequestWeightGovernor


async def smoke(artifact_path: Path, symbol: str) -> dict[str, object]:
    document = json.loads(artifact_path.read_text(encoding="utf-8"))
    digest = trend_artifact_sha256(document)
    artifact = load_frozen_trend_artifact(str(artifact_path), digest)
    client = BinanceHttpClient(
        transport=HttpxTransport(
            base_url="https://fapi.binance.com", timeout_seconds=8, concurrency=2
        ),
        governor=RequestWeightGovernor(
            limit=2400, headroom=Decimal("0.25"), monotonic=time.monotonic
        ),
        max_retries=1,
    )
    data = TrendMarketData(
        client=client,
        arbiter=ResourceArbiter(rapid_concurrency=1),
        now_ms=lambda: int(time.time() * 1000),
        concurrency=1,
    )
    try:
        await data.refresh_universe()
        if symbol not in data.universe:
            raise ValueError("smoke symbol is outside the eligible universe")
        evaluation_time = int(time.time() * 1000) // 60_000 * 60_000
        candles = tuple(await data.candles(symbol, evaluation_time))
        if len(candles) != 75:
            raise ValueError("live smoke did not receive exactly 75 closed candles")
        evaluator = FrozenTrendEvaluator(artifact, tick_sizes=data.tick_sizes)
        result = evaluator(candles, 1)
        return {
            "mode": "live-read-only",
            "symbol": symbol,
            "universe_count": len(data.universe),
            "closed_candles": len(candles),
            "tick_size_present": symbol in data.tick_sizes,
            "policy_sha256": digest,
            "candidate": (
                result is not None
                and result.candidate.score >= artifact.lifecycle.score_threshold
            ),
            "account_or_order_calls": 0,
        }
    finally:
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifact",
        type=Path,
        default=Path("config/trend-production-policy-v1.json"),
    )
    parser.add_argument("--symbol", default="SOLUSDT")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(smoke(args.artifact, args.symbol)), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
