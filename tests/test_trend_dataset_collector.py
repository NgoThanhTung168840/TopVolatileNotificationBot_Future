from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import cast

import pytest

from top_futures_notification_bot.binance_http import ContractError
from top_futures_notification_bot.trend_dataset_collector import (
    CollectionCycle,
    CollectorPlan,
    T2DatasetWriter,
    build_execution_rows,
    build_historical_cycles,
    floor_closed_minute,
    parse_closed_klines,
    parse_historical_klines,
    select_top_symbols,
)


def exchange_payload(count: int = 22) -> dict[str, object]:
    return {
        "rateLimits": [
            {
                "rateLimitType": "REQUEST_WEIGHT",
                "interval": "MINUTE",
                "intervalNum": 1,
                "limit": 2400,
            }
        ],
        "symbols": [
            {
                "symbol": f"S{index:02d}USDT",
                "quoteAsset": "USDT",
                "contractType": "PERPETUAL",
                "status": "TRADING",
            }
            for index in range(count)
        ],
    }


def ticker_payload(count: int = 22) -> list[dict[str, str]]:
    return [
        {"symbol": f"S{index:02d}USDT", "quoteVolume": str(index * 1000 + 1)}
        for index in range(count)
    ]


def klines(evaluation: int) -> list[list[object]]:
    first = evaluation - 75 * 60_000
    return [
        [
            first + index * 60_000,
            "100",
            "102",
            "99",
            "101",
            "1",
            first + index * 60_000 + 59_999,
            "1000",
            10,
            "0",
            "0",
            "0",
        ]
        for index in range(75)
    ]


def test_plan_and_minute_contracts_are_strict() -> None:
    assert CollectorPlan().duration_seconds == 21_600
    assert floor_closed_minute(120_999) == 120_000
    with pytest.raises(ValueError):
        CollectorPlan(symbol_count=19)
    with pytest.raises(ValueError):
        CollectorPlan(duration_seconds=7 * 24 * 60 * 60 + 1)
    with pytest.raises(ValueError):
        CollectorPlan(interval_seconds=59)
    with pytest.raises(ValueError):
        floor_closed_minute(True)


def test_top_twenty_are_deterministic_and_scope_filtered() -> None:
    exchange = exchange_payload()
    symbols = cast(list[dict[str, object]], exchange["symbols"])
    symbols.append(
        {
            "symbol": "币安人生USDT",
            "quoteAsset": "USDT",
            "contractType": "PERPETUAL",
            "status": "TRADING",
        }
    )
    selected = select_top_symbols(exchange, ticker_payload())
    assert selected == tuple(f"S{index:02d}USDT" for index in range(21, 1, -1))
    with pytest.raises(ContractError):
        select_top_symbols(exchange_payload(19), ticker_payload(19))


def test_closed_kline_parser_requires_exact_causal_contiguous_window() -> None:
    evaluation = 6_000_000
    rows = parse_closed_klines(klines(evaluation), symbol="BTCUSDT", evaluation_time_ms=evaluation)
    assert len(rows) == 75
    assert rows[-1]["open_time_ms"] == evaluation - 60_000
    bad = klines(evaluation)
    bad[20][0] = cast(int, bad[20][0]) + 60_000
    bad[20][6] = cast(int, bad[20][6]) + 60_000
    with pytest.raises(ContractError, match="duplicate or non-contiguous"):
        parse_closed_klines(bad, symbol="BTCUSDT", evaluation_time_ms=evaluation)


def test_historical_parser_and_replay_are_causal() -> None:
    evaluation = 6_000_000
    parsed = parse_historical_klines(klines(evaluation), symbol="BTCUSDT")
    candles = {f"S{index:02d}USDT": parsed for index in range(20)}
    symbols = tuple(candles)
    cycles = build_historical_cycles(symbols=symbols, candles=candles)
    assert len(cycles) == 1
    assert cycles[0].evaluation_time_ms == evaluation
    assert len(cycles[0].candle_rows) == 20 * 75
    assert len(cycles[0].execution_rows) == 20
    assert cycles[0].execution_rows[0]["execution_source"] == "CANDLE_5M_QUOTE_VOLUME_PROXY"
    assert cycles[0].execution_rows[0]["candle_cutoff_time_ms"] == evaluation


def test_execution_rows_capture_causal_execution_fields_and_rejections() -> None:
    evaluation = 6_000_000
    candle_rows = parse_closed_klines(
        klines(evaluation), symbol="BTCUSDT", evaluation_time_ms=evaluation
    )
    books = [
        {
            "symbol": "BTCUSDT",
            "bidPrice": "100",
            "bidQty": "5",
            "askPrice": "101",
            "askQty": "4",
            "time": evaluation - 100,
        }
    ]
    premiums = [
        {
            "symbol": "BTCUSDT",
            "markPrice": "100.5",
            "indexPrice": "100",
            "lastFundingRate": "0.0001",
            "time": evaluation - 80,
        }
    ]
    rows, rejected = build_execution_rows(
        symbols=("BTCUSDT",),
        evaluation_time_ms=evaluation,
        candles={"BTCUSDT": candle_rows},
        book_payload=books,
        premium_payload=premiums,
    )
    assert rejected == {}
    assert len(rows) == 1
    assert rows[0]["book_age_ms"] == 100
    assert rows[0]["premium_age_ms"] == 80
    assert rows[0]["last_mark_bps"] == "49.75124378109452736318407960"

    books[0]["bidPrice"] = "NaN"
    rows, rejected = build_execution_rows(
        symbols=("BTCUSDT",),
        evaluation_time_ms=evaluation,
        candles={"BTCUSDT": candle_rows},
        book_payload=books,
        premium_payload=premiums,
    )
    assert rows == ()
    assert rejected["BTCUSDT"].startswith("ContractError:")


def test_writer_deduplicates_candles_and_emits_hashed_manifest(tmp_path: Path) -> None:
    plan = CollectorPlan(duration_seconds=60, symbol_count=20)
    symbols = tuple(f"S{index:02d}USDT" for index in range(20))
    writer = T2DatasetWriter(tmp_path / "run", started_at_ms=1_000, symbols=symbols, plan=plan)
    candle = {
        "schema_version": "t2.1-candle-v1",
        "symbol": symbols[0],
        "open_time_ms": 60_000,
    }
    execution = {
        "schema_version": "t2.1-execution-v1",
        "symbol": symbols[0],
        "evaluation_time_ms": 120_000,
    }
    cycle = CollectionCycle(120_000, (candle,), (execution,), {})
    writer.append(cycle)
    writer.append(cycle)
    manifest_path = writer.finalize(status="COMPLETE", ended_at_ms=61_000)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["counts"] == {
        "cycles": 2,
        "candles": 1,
        "execution": 2,
        "rejections": 0,
    }
    candle_bytes = (tmp_path / "run" / "candles.jsonl").read_bytes()
    assert manifest["files"]["candles.jsonl"]["sha256"] == hashlib.sha256(candle_bytes).hexdigest()
    assert manifest["status"] == "COMPLETE"


def test_writer_rejects_reuse_and_invalid_status(tmp_path: Path) -> None:
    plan = CollectorPlan(duration_seconds=60, symbol_count=20)
    symbols = tuple(f"S{index:02d}USDT" for index in range(20))
    writer = T2DatasetWriter(tmp_path / "run", started_at_ms=1_000, symbols=symbols, plan=plan)
    with pytest.raises(ValueError):
        writer.finalize(status="GO", ended_at_ms=2_000)
    writer.finalize(status="INTERRUPTED", ended_at_ms=2_000)
    with pytest.raises(RuntimeError):
        writer.finalize(status="INTERRUPTED", ended_at_ms=2_000)
