"""Backfill Binance USD-M 1m history and materialize a causal T2 replay dataset."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    HttpxTransport,
)
from top_futures_notification_bot.trend_dataset_collector import (
    MINUTE_MS,
    WARMUP_CANDLES,
    CollectorPlan,
    T2DatasetWriter,
    build_historical_cycles,
    fetch_historical_candles,
    floor_closed_minute,
    historical_run_directory,
    select_top_symbols,
)
from top_futures_notification_bot.weight import RequestWeightGovernor


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, choices=range(1, 8))
    parser.add_argument("--symbols", type=int, default=20)
    parser.add_argument(
        "--end",
        help="exclusive UTC end, ISO-8601 (default: current last closed minute)",
    )
    parser.add_argument("--output-root", type=Path, default=Path(".t2-data"))
    return parser.parse_args()


def parse_end_time(value: str | None) -> int:
    if value is None:
        return floor_closed_minute(time.time_ns() // 1_000_000)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("--end must include a timezone")
    timestamp = int(parsed.astimezone(UTC).timestamp() * 1000)
    if timestamp % MINUTE_MS:
        raise ValueError("--end must be minute-aligned")
    return timestamp


async def backfill(args: argparse.Namespace) -> Path:
    end_time_ms = parse_end_time(args.end)
    duration_seconds = args.days * 24 * 60 * 60
    plan = CollectorPlan(duration_seconds=duration_seconds, symbol_count=args.symbols)
    first_cutoff_ms = end_time_ms - duration_seconds * 1000 + MINUTE_MS
    first_open_ms = first_cutoff_ms - WARMUP_CANDLES * MINUTE_MS
    transport = HttpxTransport(
        base_url="https://fapi.binance.com", timeout_seconds=8, concurrency=6
    )
    governor = RequestWeightGovernor(limit=2400, headroom=Decimal("0.25"), monotonic=time.monotonic)
    client = BinanceHttpClient(transport=transport, governor=governor, max_retries=2)
    writer: T2DatasetWriter | None = None
    try:
        deadline = BatchDeadline.after(30)
        exchange, ticker = await asyncio.gather(
            client.get_json("/fapi/v1/exchangeInfo", documented_weight=1, deadline=deadline),
            client.get_json("/fapi/v1/ticker/24hr", documented_weight=40, deadline=deadline),
        )
        symbols = select_top_symbols(exchange, ticker, count=plan.symbol_count)
        output = historical_run_directory(args.output_root, end_time_ms=end_time_ms, days=args.days)
        writer = T2DatasetWriter(
            output,
            started_at_ms=first_cutoff_ms,
            symbols=symbols,
            plan=plan,
            acquisition_mode="HISTORICAL_REST_REPLAY",
        )
        print(
            f"historical backfill started: symbols={len(symbols)} days={args.days} "
            f"end={end_time_ms} output={output}",
            flush=True,
        )
        candles = await fetch_historical_candles(
            client=client,
            symbols=symbols,
            first_open_time_ms=first_open_ms,
            end_time_ms=end_time_ms,
        )
        cycles = build_historical_cycles(symbols=symbols, candles=candles)
        for number, cycle in enumerate(cycles, 1):
            writer.append(cycle)
            if number % 500 == 0 or number == len(cycles):
                print(f"replay={number}/{len(cycles)}", flush=True)
        return writer.finalize(status="COMPLETE", ended_at_ms=end_time_ms)
    except BaseException as exc:
        if writer is not None:
            writer.finalize(status="FAILED", ended_at_ms=end_time_ms, failure=type(exc).__name__)
        raise
    finally:
        await client.aclose()


def main() -> int:
    try:
        manifest = asyncio.run(backfill(parse_args()))
    except KeyboardInterrupt:
        print("historical backfill interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"historical backfill failed: {exc}", file=sys.stderr)
        return 2
    print(manifest)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    return 0 if payload["status"] == "COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
