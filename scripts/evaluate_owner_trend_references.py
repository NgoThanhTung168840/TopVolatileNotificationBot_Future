"""Fetch and causally replay owner-provided short-term trend acceptance cases."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    HttpxTransport,
)
from top_futures_notification_bot.trend_dataset_collector import fetch_historical_candles
from top_futures_notification_bot.trend_features import (
    TrendCandle,
    TrendDirection,
    evaluate_trend_features,
)
from top_futures_notification_bot.weight import RequestWeightGovernor

MINUTE_MS = 60_000


def _timestamp(value: str) -> int:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("owner timestamps must include timezone")
    return int(parsed.timestamp() * 1000)


def _direction(value: str) -> TrendDirection:
    if value not in {"UP", "DOWN"}:
        raise ValueError("owner direction must be UP or DOWN")
    return TrendDirection(value)


def _qualifying_window(
    features: Any, direction: TrendDirection, *, elapsed_minutes: int
) -> int | None:
    opposite = TrendDirection.DOWN if direction is TrendDirection.UP else TrendDirection.UP
    for minutes, confirmation_minutes in ((5, 10), (10, 15), (15, None)):
        if elapsed_minutes < minutes - 1:
            continue
        primary = features.window(minutes)
        confirmation = (
            None if confirmation_minutes is None else features.window(confirmation_minutes)
        )
        if (
            primary.direction is direction
            and primary.return_vol_strength >= 3
            and primary.directional_efficiency >= Decimal("0.55")
            and primary.progressive_close_ratio >= Decimal("0.60")
            and primary.r_squared >= 0.65
            and primary.structure >= Decimal("0.55")
            and (confirmation is None or confirmation.direction is not opposite)
        ):
            return minutes
    return None


def _candle(row: dict[str, Any]) -> TrendCandle:
    return TrendCandle(
        symbol=str(row["symbol"]),
        open_time_ms=int(row["open_time_ms"]),
        close_time_ms=int(row["close_time_ms"]),
        open=Decimal(str(row["open"])),
        high=Decimal(str(row["high"])),
        low=Decimal(str(row["low"])),
        close=Decimal(str(row["close"])),
        quote_volume=Decimal(str(row["quote_volume"])),
        trade_count=int(row["trade_count"]),
        is_closed=True,
        source_event_time_ms=int(row["close_time_ms"]),
    )


async def evaluate(input_path: Path, output_path: Path) -> Path:
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    samples = payload.get("samples") if isinstance(payload, dict) else None
    if not isinstance(samples, list):
        raise ValueError("owner reference file must contain samples")
    transport = HttpxTransport(
        base_url="https://fapi.binance.com", timeout_seconds=8, concurrency=4
    )
    governor = RequestWeightGovernor(limit=2400, headroom=Decimal("0.25"), monotonic=time.monotonic)
    client = BinanceHttpClient(transport=transport, governor=governor, max_retries=2)
    results: list[dict[str, Any]] = []
    try:
        exchange = await client.get_json(
            "/fapi/v1/exchangeInfo", documented_weight=1, deadline=BatchDeadline.after(30)
        )
        symbols = exchange.get("symbols") if isinstance(exchange, dict) else None
        if not isinstance(symbols, list):
            raise ValueError("exchangeInfo symbols are required")
        tick_sizes: dict[str, Decimal] = {}
        for item in symbols:
            if not isinstance(item, dict) or not isinstance(item.get("symbol"), str):
                continue
            filters = item.get("filters")
            if not isinstance(filters, list):
                continue
            price_filter = next(
                (
                    entry
                    for entry in filters
                    if isinstance(entry, dict) and entry.get("filterType") == "PRICE_FILTER"
                ),
                None,
            )
            if isinstance(price_filter, dict):
                tick_sizes[item["symbol"]] = Decimal(str(price_filter["tickSize"]))
        for sample in samples:
            if not isinstance(sample, dict):
                raise ValueError("owner samples must be objects")
            symbol = str(sample["symbol"])
            direction = _direction(str(sample["direction"]))
            data_start = _timestamp(str(sample["data_start"]))
            data_end = _timestamp(str(sample["data_end"]))
            fetch_start = data_start - 75 * MINUTE_MS
            rows = await fetch_historical_candles(
                client=client,
                symbols=(symbol,),
                first_open_time_ms=fetch_start,
                end_time_ms=data_end + MINUTE_MS,
                concurrency=1,
            )
            candles = [_candle(dict(row)) for row in rows[symbol]]
            first_signal: int | None = None
            evidence: dict[str, Any] | None = None
            expected_evaluations: list[dict[str, Any]] = []
            trend_start = _timestamp(str(sample["trend_start"]))
            trend_end = _timestamp(str(sample["trend_end"]))
            expected_start = _timestamp(str(sample["expected_alert_start"]))
            expected_end = _timestamp(str(sample["expected_alert_end"])) + MINUTE_MS
            close_by_open = {item.open_time_ms: item.close for item in candles}
            trend_start_close = close_by_open.get(trend_start)
            trend_end_close = close_by_open.get(trend_end)
            for index in range(74, len(candles)):
                evaluation_time = candles[index].close_time_ms + 1
                if not trend_start <= evaluation_time <= trend_end + MINUTE_MS:
                    continue
                features = evaluate_trend_features(
                    candles[index - 74 : index + 1],
                    evaluation_time_ms=evaluation_time,
                    tick_size=tick_sizes[symbol],
                )
                elapsed_minutes = (evaluation_time - trend_start) // MINUTE_MS
                qualifying_window = _qualifying_window(
                    features, direction, elapsed_minutes=elapsed_minutes
                )
                if expected_start <= evaluation_time <= expected_end:
                    expected_evaluations.append(
                        {
                            "evaluation_time_ms": evaluation_time,
                            "qualifying_window": qualifying_window,
                            "windows": [
                                {
                                    "minutes": item.minutes,
                                    "direction": item.direction.value,
                                    "return_vol_strength": item.return_vol_strength,
                                    "efficiency": str(item.directional_efficiency),
                                    "progressive": str(item.progressive_close_ratio),
                                    "r_squared": item.r_squared,
                                    "structure": str(item.structure),
                                }
                                for item in features.windows
                            ],
                        }
                    )
                if qualifying_window is not None and first_signal is None:
                    first_signal = evaluation_time
                    primary = features.window(qualifying_window)
                    evidence = {
                        "window_minutes": qualifying_window,
                        "return_vol_strength": primary.return_vol_strength,
                        "efficiency": str(primary.directional_efficiency),
                        "progressive": str(primary.progressive_close_ratio),
                        "r_squared": primary.r_squared,
                        "structure": str(primary.structure),
                    }
            results.append(
                {
                    "sample_id": sample["sample_id"],
                    "symbol": symbol,
                    "expected_direction": direction.value,
                    "first_signal_ms": first_signal,
                    "expected_alert_start_ms": expected_start,
                    "expected_alert_end_ms": expected_end,
                    "passed": (
                        first_signal is not None and expected_start <= first_signal <= expected_end
                    ),
                    "evidence": evidence,
                    "expected_evaluations": expected_evaluations,
                    "candle_count": len(candles),
                    "trend_start_close": (
                        None if trend_start_close is None else str(trend_start_close)
                    ),
                    "trend_end_close": None if trend_end_close is None else str(trend_end_close),
                    "trend_return_percent": (
                        None
                        if trend_start_close is None or trend_end_close is None
                        else str((trend_end_close / trend_start_close - 1) * Decimal("100"))
                    ),
                    "candle_sha256": hashlib.sha256(
                        json.dumps(rows[symbol], sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest(),
                }
            )
    finally:
        await client.aclose()
    report = {
        "schema_version": "owner-trend-acceptance-report-v1",
        "source": "https://fapi.binance.com/fapi/v1/klines",
        "case_count": len(results),
        "passed_count": sum(bool(item["passed"]) for item in results),
        "all_passed": all(bool(item["passed"]) for item in results),
        "results": results,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    path = asyncio.run(evaluate(args.input, args.output))
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
