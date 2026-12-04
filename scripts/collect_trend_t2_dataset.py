"""Collect a bounded public 24-hour T2.1 calibration dataset."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    HttpxTransport,
)
from top_futures_notification_bot.trend_dataset_collector import (
    CollectionCycle,
    CollectorPlan,
    T2DatasetWriter,
    T2ExecutionCollector,
    default_run_directory,
    select_top_symbols,
)
from top_futures_notification_bot.weight import RequestWeightGovernor


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, default=24.0)
    parser.add_argument("--symbols", type=int, default=20)
    parser.add_argument("--output-root", type=Path, default=Path(".t2-data"))
    return parser.parse_args()


async def collect(args: argparse.Namespace) -> Path:
    seconds = round(args.hours * 3600)
    if not 1 <= seconds <= 24 * 3600:
        raise ValueError("--hours must be positive and no greater than 24")
    plan = CollectorPlan(duration_seconds=seconds, symbol_count=args.symbols)
    transport = HttpxTransport(
        base_url="https://fapi.binance.com", timeout_seconds=5, concurrency=8
    )
    governor = RequestWeightGovernor(limit=2400, headroom=Decimal("0.25"), monotonic=time.monotonic)
    client = BinanceHttpClient(transport=transport, governor=governor, max_retries=2)
    started_ms = time.time_ns() // 1_000_000
    writer: T2DatasetWriter | None = None
    try:
        deadline = BatchDeadline.after(30)
        exchange = await client.get_json(
            "/fapi/v1/exchangeInfo", documented_weight=1, deadline=deadline
        )
        ticker = await client.get_json(
            "/fapi/v1/ticker/24hr", documented_weight=40, deadline=deadline
        )
        symbols = select_top_symbols(exchange, ticker, count=plan.symbol_count)
        writer = T2DatasetWriter(
            default_run_directory(args.output_root),
            started_at_ms=started_ms,
            symbols=symbols,
            plan=plan,
        )
        print(
            f"collector started: symbols={len(symbols)} duration={seconds}s output={writer.root}",
            flush=True,
        )

        def progress(number: int, cycle: CollectionCycle) -> None:
            execution_rows = len(cycle.execution_rows)
            rejected = len(cycle.rejected)
            evaluated = cycle.evaluation_time_ms
            print(
                f"cycle={number} evaluation_time_ms={evaluated} "
                f"execution={execution_rows} rejected={rejected}",
                flush=True,
            )

        await T2ExecutionCollector(client=client, symbols=symbols, plan=plan).run(
            writer, on_cycle=progress
        )
        return writer.finalize(status="COMPLETE", ended_at_ms=time.time_ns() // 1_000_000)
    except asyncio.CancelledError:
        if writer is None:
            raise
        return writer.finalize(
            status="INTERRUPTED", ended_at_ms=time.time_ns() // 1_000_000
        )
    except BaseException as exc:
        if writer is not None:
            writer.finalize(
                status="FAILED",
                ended_at_ms=time.time_ns() // 1_000_000,
                failure=type(exc).__name__,
            )
        raise
    finally:
        await client.aclose()


def main() -> int:
    try:
        manifest = asyncio.run(collect(parse_args()))
    except KeyboardInterrupt:
        print("collector interrupted before dataset initialization", file=sys.stderr)
        return 130
    except (ValueError, RuntimeError) as exc:
        print(f"collector failed: {exc}", file=sys.stderr)
        return 2
    print(manifest)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    return 0 if payload["status"] == "COMPLETE" else 130


if __name__ == "__main__":
    raise SystemExit(main())
