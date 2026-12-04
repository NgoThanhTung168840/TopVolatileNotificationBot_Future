"""Read-only live WSS contract smoke producing redacted 30-window evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any

from top_futures_notification_bot.endpoints import BINANCE_RAPID_WS_URL
from top_futures_notification_bot.rapid_detection import RapidRingBuffers
from top_futures_notification_bot.rapid_event_parser import parse_rapid_frame
from top_futures_notification_bot.rapid_resilience import (
    IndependentEventTimeOracle,
    reconcile_window,
)
from top_futures_notification_bot.rapid_ws_client import WebsocketsConnector


async def collect_reconciliation(
    *, symbols: frozenset[str], samples: int = 30, deadline_seconds: float = 180
) -> list[dict[str, Any]]:
    if not symbols or samples != 30 or deadline_seconds <= 0:
        raise ValueError("live reconciliation requires symbols, exactly 30 samples and a deadline")
    connector = WebsocketsConnector()
    connection = await connector.connect(BINANCE_RAPID_WS_URL)
    ring = RapidRingBuffers(now_ms=lambda: int(time.time() * 1000))
    oracle = IndependentEventTimeOracle()
    rows: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(deadline_seconds):
            while len(rows) < samples:
                frame = await connection.recv()
                parsed = parse_rapid_frame(
                    frame,
                    universe=symbols,
                    received_monotonic=time.monotonic(),
                    now_ms=int(time.time() * 1000),
                    future_tolerance_ms=5_000,
                )
                for observation in parsed.accepted:
                    oracle_result = oracle.accept(observation)
                    if ring.accept(observation).observation is None:
                        continue
                    window = ring.evaluate(observation)
                    if window.evaluation is None or oracle_result is None:
                        continue
                    row = reconcile_window(len(rows) + 1, window.evaluation, oracle=oracle_result)
                    rows.append(
                        {
                            "sample_id": row.sample_id,
                            "capture_utc": row.capture_utc,
                            "source": row.source,
                            "schema": row.schema,
                            "symbol": row.symbol,
                            "currentE": row.current_event_time_ms,
                            "cutoffE": row.cutoff_event_time_ms,
                            "referenceE": row.reference_event_time_ms,
                            "engine_return_percent": str(row.engine_return_percent),
                            "oracle_return_percent": str(row.oracle_return_percent),
                            "delta_percent": str(row.delta_percent),
                            "valid": row.valid,
                        }
                    )
                    if len(rows) == samples:
                        break
    finally:
        await asyncio.wait_for(connection.close(), timeout=5)
    return rows


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", required=True, help="Comma-separated approved universe subset")
    parser.add_argument("--deadline-seconds", type=float, default=180)
    parser.add_argument(
        "--i-understand-live-public-network",
        action="store_true",
        help="Required explicit opt-in; the tool never contacts Telegram",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    if not args.i_understand_live_public_network:
        print(json.dumps({"status": "BLOCKED", "reason": "EXPLICIT_LIVE_OPT_IN_REQUIRED"}))
        return 2
    symbols = frozenset(item.strip().upper() for item in args.symbols.split(",") if item.strip())
    try:
        rows = asyncio.run(
            collect_reconciliation(symbols=symbols, deadline_seconds=args.deadline_seconds)
        )
    except (TimeoutError, OSError, RuntimeError, ValueError):
        print(json.dumps({"status": "NO_GO", "reason": "LIVE_RECONCILIATION_FAILED"}))
        return 1
    print(
        json.dumps(
            {
                "status": "PASS" if all(row["valid"] for row in rows) else "NO_GO",
                "samples": len(rows),
                "rows": rows,
            },
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
