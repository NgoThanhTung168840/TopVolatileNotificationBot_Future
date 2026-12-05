"""Bounded six-hour public Binance dataset collector for T2 calibration.

The collector is deliberately independent from the five-minute report runtime.  It
uses only allow-listed public REST routes and writes append-only JSONL plus a
content-addressed manifest.  No API key, order route or Telegram dependency exists.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any

from .binance_http import BatchDeadline, BinanceHttpClient, ContractError
from .universe import parse_exchange_info

MINUTE_MS = 60_000
WARMUP_CANDLES = 75
DEFAULT_DURATION_SECONDS = 6 * 60 * 60
MAX_BACKFILL_SECONDS = 7 * 24 * 60 * 60
DEFAULT_SYMBOL_COUNT = 20
_SUPPORTED_SYMBOL = re.compile(r"^[A-Z0-9_]{2,40}$")


@dataclass(frozen=True, slots=True)
class CollectorPlan:
    duration_seconds: int = DEFAULT_DURATION_SECONDS
    symbol_count: int = DEFAULT_SYMBOL_COUNT
    interval_seconds: int = 60
    request_deadline_seconds: int = 45
    kline_concurrency: int = 8

    def __post_init__(self) -> None:
        values = (
            self.duration_seconds,
            self.symbol_count,
            self.interval_seconds,
            self.request_deadline_seconds,
            self.kline_concurrency,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in values
        ):
            raise ValueError("collector plan values must be positive integers")
        if self.symbol_count < 20:
            raise ValueError("T2.1 requires at least 20 symbols")
        if self.duration_seconds > MAX_BACKFILL_SECONDS:
            raise ValueError("T2 dataset duration cannot exceed seven days")
        if self.interval_seconds < 60:
            raise ValueError("collection interval cannot be shorter than one minute")


@dataclass(frozen=True, slots=True)
class CollectionCycle:
    evaluation_time_ms: int
    candle_rows: tuple[Mapping[str, Any], ...]
    execution_rows: tuple[Mapping[str, Any], ...]
    rejected: Mapping[str, str]


def floor_closed_minute(now_ms: int) -> int:
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    return now_ms // MINUTE_MS * MINUTE_MS


def select_top_symbols(
    exchange_payload: Any, ticker_payload: Any, *, count: int = DEFAULT_SYMBOL_COUNT
) -> tuple[str, ...]:
    if isinstance(count, bool) or not isinstance(count, int) or count < 20:
        raise ValueError("count must be an integer >= 20")
    if not isinstance(exchange_payload, dict) or not isinstance(
        exchange_payload.get("symbols"), list
    ):
        raise ContractError("exchangeInfo must contain a symbols array")
    # Binance may list Unicode-named contracts that the bot intentionally does not
    # support. Filter those out before applying the existing strict universe parser.
    filtered_exchange = dict(exchange_payload)
    filtered_exchange["symbols"] = [
        raw
        for raw in exchange_payload["symbols"]
        if isinstance(raw, dict)
        and isinstance(raw.get("symbol"), str)
        and _SUPPORTED_SYMBOL.fullmatch(raw["symbol"]) is not None
    ]
    universe = parse_exchange_info(filtered_exchange).symbols
    if not isinstance(ticker_payload, list):
        raise ContractError("ticker 24h response must be an array")
    volumes: dict[str, Decimal] = {}
    for raw in ticker_payload:
        if not isinstance(raw, dict) or not isinstance(raw.get("symbol"), str):
            continue
        symbol = raw["symbol"]
        if symbol not in universe or symbol in volumes:
            continue
        volumes[symbol] = _decimal(raw.get("quoteVolume"), "quoteVolume", allow_zero=True)
    ordered = tuple(sorted(volumes, key=lambda symbol: (-volumes[symbol], symbol))[:count])
    if len(ordered) < count:
        raise ContractError(f"ticker 24h produced fewer than {count} eligible symbols")
    return ordered


def parse_closed_klines(
    payload: Any, *, symbol: str, evaluation_time_ms: int
) -> tuple[dict[str, Any], ...]:
    if not isinstance(payload, list) or len(payload) != WARMUP_CANDLES:
        raise ContractError("expected exactly 75 one-minute klines")
    rows: list[dict[str, Any]] = []
    for raw in payload:
        if not isinstance(raw, list) or len(raw) != 12:
            raise ContractError("kline must contain exactly 12 fields")
        open_time = _strict_int(raw[0], "openTime")
        close_time = _strict_int(raw[6], "closeTime")
        trade_count = _strict_int(raw[8], "tradeCount")
        if open_time % MINUTE_MS or close_time != open_time + MINUTE_MS - 1:
            raise ContractError("kline is not one-minute aligned")
        if close_time >= evaluation_time_ms or trade_count < 0:
            raise ContractError("kline is open/future or has invalid trades")
        open_price = _decimal(raw[1], "open")
        high = _decimal(raw[2], "high")
        low = _decimal(raw[3], "low")
        close = _decimal(raw[4], "close")
        quote_volume = _decimal(raw[7], "quoteVolume", allow_zero=True)
        if low > min(open_price, close) or high < max(open_price, close):
            raise ContractError("kline OHLC is inconsistent")
        rows.append(
            {
                "schema_version": "t2.1-candle-v1",
                "symbol": symbol,
                "open_time_ms": open_time,
                "close_time_ms": close_time,
                "open": str(open_price),
                "high": str(high),
                "low": str(low),
                "close": str(close),
                "quote_volume": str(quote_volume),
                "trade_count": trade_count,
            }
        )
    opens = [int(row["open_time_ms"]) for row in rows]
    if len(set(opens)) != WARMUP_CANDLES or any(
        current - previous != MINUTE_MS for previous, current in pairwise(opens)
    ):
        raise ContractError("kline series is duplicate or non-contiguous")
    if opens[-1] != evaluation_time_ms - MINUTE_MS:
        raise ContractError("kline series does not end at the last closed minute")
    return tuple(rows)


def build_execution_rows(
    *,
    symbols: Sequence[str],
    evaluation_time_ms: int,
    candles: Mapping[str, Sequence[Mapping[str, Any]]],
    book_payload: Any,
    premium_payload: Any,
) -> tuple[tuple[Mapping[str, Any], ...], Mapping[str, str]]:
    books = _index_payload(book_payload, "bookTicker")
    premiums = _index_payload(premium_payload, "premiumIndex")
    rows: list[Mapping[str, Any]] = []
    rejected: dict[str, str] = {}
    for symbol in symbols:
        try:
            candle = candles[symbol][-1]
            book, premium = books[symbol], premiums[symbol]
            bid = _decimal(book.get("bidPrice"), "bidPrice")
            ask = _decimal(book.get("askPrice"), "askPrice")
            bid_qty = _decimal(book.get("bidQty"), "bidQty")
            ask_qty = _decimal(book.get("askQty"), "askQty")
            book_time = _strict_int(book.get("time"), "book.time")
            mark = _decimal(premium.get("markPrice"), "markPrice")
            index = _decimal(premium.get("indexPrice"), "indexPrice")
            funding = _decimal(premium.get("lastFundingRate"), "lastFundingRate", signed=True)
            premium_time = _strict_int(premium.get("time"), "premium.time")
            last = _decimal(candle["close"], "lastPrice")
            if ask < bid:
                raise ContractError("ask is below bid")
            spread = (ask - bid) / ((ask + bid) / 2) * Decimal("10000")
            top_notional = min(bid * bid_qty, ask * ask_qty)
            ages = (evaluation_time_ms - book_time, evaluation_time_ms - premium_time)
            if any(age < 0 for age in ages):
                raise ContractError("execution snapshot is from the future")
            rows.append(
                {
                    "schema_version": "t2.1-execution-v1",
                    "symbol": symbol,
                    "evaluation_time_ms": evaluation_time_ms,
                    "candle_cutoff_time_ms": int(candle["close_time_ms"]) + 1,
                    "final_open_time_ms": candle["open_time_ms"],
                    "final_close_time_ms": candle["close_time_ms"],
                    "last_price": str(last),
                    "mark_price": str(mark),
                    "index_price": str(index),
                    "bid_price": str(bid),
                    "bid_qty": str(bid_qty),
                    "ask_price": str(ask),
                    "ask_qty": str(ask_qty),
                    "spread_bps": str(spread),
                    "top_book_notional": str(top_notional),
                    "last_mark_bps": str(abs(last - mark) / mark * Decimal("10000")),
                    "funding_rate": str(funding),
                    "basis_percent": str((mark - index) / index * Decimal("100")),
                    "book_time_ms": book_time,
                    "premium_time_ms": premium_time,
                    "book_age_ms": ages[0],
                    "premium_age_ms": ages[1],
                }
            )
        except (
            ContractError,
            KeyError,
            IndexError,
            InvalidOperation,
            TypeError,
            ValueError,
        ) as exc:
            rejected[symbol] = f"{type(exc).__name__}:{exc}"
    return tuple(rows), rejected


class T2DatasetWriter:
    def __init__(
        self,
        root: Path,
        *,
        started_at_ms: int,
        symbols: Sequence[str],
        plan: CollectorPlan,
        acquisition_mode: str = "LIVE_REST",
    ) -> None:
        if acquisition_mode not in {"LIVE_REST", "HISTORICAL_REST_REPLAY"}:
            raise ValueError("unsupported acquisition mode")
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        self._candles_path = self.root / "candles.jsonl"
        self._execution_path = self.root / "execution.jsonl"
        self._errors_path = self.root / "errors.jsonl"
        self._candles = self._candles_path.open("x", encoding="utf-8", newline="\n")
        self._execution = self._execution_path.open("x", encoding="utf-8", newline="\n")
        self._errors = self._errors_path.open("x", encoding="utf-8", newline="\n")
        self._seen: dict[str, set[int]] = {symbol: set() for symbol in symbols}
        self._started = started_at_ms
        self._symbols = tuple(symbols)
        self._plan = plan
        self._acquisition_mode = acquisition_mode
        self._cycles = self._execution_rows = self._candle_rows = self._rejections = 0
        self._closed = False

    def append(self, cycle: CollectionCycle) -> None:
        if self._closed:
            raise RuntimeError("dataset writer is closed")
        for row in cycle.candle_rows:
            symbol, open_time = str(row["symbol"]), int(row["open_time_ms"])
            if open_time not in self._seen[symbol]:
                self._write(self._candles, row)
                self._seen[symbol].add(open_time)
                self._candle_rows += 1
        for row in cycle.execution_rows:
            self._write(self._execution, row)
            self._execution_rows += 1
        for symbol, reason in cycle.rejected.items():
            self._write(
                self._errors,
                {
                    "evaluation_time_ms": cycle.evaluation_time_ms,
                    "symbol": symbol,
                    "reason": reason,
                },
            )
            self._rejections += 1
        self._cycles += 1
        for handle in (self._candles, self._execution, self._errors):
            handle.flush()

    def finalize(self, *, status: str, ended_at_ms: int, failure: str | None = None) -> Path:
        if self._closed:
            raise RuntimeError("dataset writer already finalized")
        if status not in {"COMPLETE", "INTERRUPTED", "FAILED"}:
            raise ValueError("invalid collection status")
        for handle in (self._candles, self._execution, self._errors):
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
        self._closed = True
        manifest = {
            "schema_version": "t2.1-manifest-v1",
            "status": status,
            "acquisition_mode": self._acquisition_mode,
            "started_at_ms": self._started,
            "ended_at_ms": ended_at_ms,
            "duration_seconds_observed": max(0, (ended_at_ms - self._started) // 1000),
            "symbols": list(self._symbols),
            "plan": {
                "duration_seconds": self._plan.duration_seconds,
                "interval_seconds": self._plan.interval_seconds,
                "symbol_count": self._plan.symbol_count,
            },
            "counts": {
                "cycles": self._cycles,
                "candles": self._candle_rows,
                "execution": self._execution_rows,
                "rejections": self._rejections,
            },
            "files": {
                path.name: {"sha256": _sha256(path), "bytes": path.stat().st_size}
                for path in (self._candles_path, self._execution_path, self._errors_path)
            },
            "failure": failure,
        }
        manifest_path = self.root / "manifest.json"
        manifest_path.write_text(_json(manifest) + "\n", encoding="utf-8")
        return manifest_path

    @staticmethod
    def _write(handle: Any, value: Mapping[str, Any]) -> None:
        handle.write(_json(value) + "\n")


class T2ExecutionCollector:
    def __init__(
        self,
        *,
        client: BinanceHttpClient,
        symbols: Sequence[str],
        plan: CollectorPlan,
        now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
    ) -> None:
        if len(symbols) != plan.symbol_count or len(set(symbols)) != len(symbols):
            raise ValueError("symbols must be unique and match the collection plan")
        self._client, self._symbols, self._plan, self._now_ms = client, tuple(symbols), plan, now_ms

    async def collect_cycle(self) -> CollectionCycle:
        candle_cutoff = floor_closed_minute(self._now_ms())
        deadline = BatchDeadline.after(self._plan.request_deadline_seconds)
        book_task = asyncio.create_task(
            self._client.get_json(
                "/fapi/v1/ticker/bookTicker", documented_weight=5, deadline=deadline
            )
        )
        premium_task = asyncio.create_task(
            self._client.get_json("/fapi/v1/premiumIndex", documented_weight=10, deadline=deadline)
        )
        semaphore = asyncio.Semaphore(self._plan.kline_concurrency)

        async def one(symbol: str) -> tuple[str, tuple[dict[str, Any], ...]]:
            async with semaphore:
                payload = await self._client.get_json(
                    "/fapi/v1/klines",
                    documented_weight=1,
                    params={
                        "symbol": symbol,
                        "interval": "1m",
                        "limit": 75,
                        "endTime": candle_cutoff - 1,
                    },
                    deadline=deadline,
                )
                return symbol, parse_closed_klines(
                    payload, symbol=symbol, evaluation_time_ms=candle_cutoff
                )

        kline_tasks = [asyncio.create_task(one(symbol)) for symbol in self._symbols]
        try:
            book_payload, premium_payload, pairs = await asyncio.gather(
                book_task, premium_task, asyncio.gather(*kline_tasks)
            )
        except BaseException:
            for task in (book_task, premium_task, *kline_tasks):
                task.cancel()
            await asyncio.gather(book_task, premium_task, *kline_tasks, return_exceptions=True)
            raise
        candles = dict(pairs)
        captured_at = self._now_ms()
        execution, rejected = build_execution_rows(
            symbols=self._symbols,
            evaluation_time_ms=captured_at,
            candles=candles,
            book_payload=book_payload,
            premium_payload=premium_payload,
        )
        return CollectionCycle(
            captured_at,
            tuple(row for symbol in self._symbols for row in candles[symbol]),
            execution,
            rejected,
        )

    async def run(
        self,
        writer: T2DatasetWriter,
        *,
        on_cycle: Callable[[int, CollectionCycle], None] | None = None,
    ) -> None:
        start = time.monotonic()
        cycle_count = 0
        while time.monotonic() - start < self._plan.duration_seconds:
            cycle_started = time.monotonic()
            async with asyncio.timeout(self._plan.request_deadline_seconds + 5):
                cycle = await self.collect_cycle()
            writer.append(cycle)
            cycle_count += 1
            if on_cycle is not None:
                on_cycle(cycle_count, cycle)
            interval_remaining = self._plan.interval_seconds - (time.monotonic() - cycle_started)
            run_remaining = self._plan.duration_seconds - (time.monotonic() - start)
            sleep_for = min(interval_remaining, run_remaining)
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)


def default_run_directory(base: Path, *, now: datetime | None = None) -> Path:
    timestamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    return base / f"t2-6h-{timestamp}"


def historical_run_directory(base: Path, *, end_time_ms: int, days: int) -> Path:
    timestamp = datetime.fromtimestamp(end_time_ms / 1000, UTC).strftime("%Y%m%dT%H%M%SZ")
    return base / f"t2-historical-{days}d-{timestamp}"


def parse_historical_klines(payload: Any, *, symbol: str) -> tuple[dict[str, Any], ...]:
    if not isinstance(payload, list) or not payload:
        raise ContractError("historical kline response must be a non-empty array")
    rows: list[dict[str, Any]] = []
    for raw in payload:
        if not isinstance(raw, list) or len(raw) != 12:
            raise ContractError("kline must contain exactly 12 fields")
        open_time = _strict_int(raw[0], "openTime")
        close_time = _strict_int(raw[6], "closeTime")
        trade_count = _strict_int(raw[8], "tradeCount")
        open_price = _decimal(raw[1], "open")
        high = _decimal(raw[2], "high")
        low = _decimal(raw[3], "low")
        close = _decimal(raw[4], "close")
        quote_volume = _decimal(raw[7], "quoteVolume", allow_zero=True)
        if open_time % MINUTE_MS or close_time != open_time + MINUTE_MS - 1:
            raise ContractError("kline is not one-minute aligned")
        if trade_count < 0 or low > min(open_price, close) or high < max(open_price, close):
            raise ContractError("historical kline fields are inconsistent")
        rows.append(
            {
                "schema_version": "t2.1-candle-v1",
                "symbol": symbol,
                "open_time_ms": open_time,
                "close_time_ms": close_time,
                "open": str(open_price),
                "high": str(high),
                "low": str(low),
                "close": str(close),
                "quote_volume": str(quote_volume),
                "trade_count": trade_count,
            }
        )
    opens = [int(row["open_time_ms"]) for row in rows]
    if len(opens) != len(set(opens)) or any(
        current - previous != MINUTE_MS for previous, current in pairwise(opens)
    ):
        raise ContractError("historical kline series is duplicate or non-contiguous")
    return tuple(rows)


def build_historical_cycles(
    *, symbols: Sequence[str], candles: Mapping[str, Sequence[Mapping[str, Any]]]
) -> tuple[CollectionCycle, ...]:
    if not symbols:
        raise ValueError("historical symbols are required")
    expected = len(candles[symbols[0]])
    if expected < WARMUP_CANDLES:
        raise ContractError("historical replay requires at least 75 candles")
    if any(len(candles[symbol]) != expected for symbol in symbols):
        raise ContractError("historical symbol candle coverage differs")
    cycles: list[CollectionCycle] = []
    for index in range(WARMUP_CANDLES - 1, expected):
        cutoff = int(candles[symbols[0]][index]["close_time_ms"]) + 1
        execution: list[Mapping[str, Any]] = []
        for symbol in symbols:
            row = candles[symbol][index]
            if int(row["close_time_ms"]) + 1 != cutoff:
                raise ContractError("historical symbols are not time-aligned")
            recent = candles[symbol][max(0, index - 4) : index + 1]
            liquidity_proxy = sum(Decimal(str(item["quote_volume"])) for item in recent)
            execution.append(
                {
                    "schema_version": "t2.1-historical-execution-v1",
                    "execution_source": "CANDLE_5M_QUOTE_VOLUME_PROXY",
                    "symbol": symbol,
                    "evaluation_time_ms": cutoff,
                    "candle_cutoff_time_ms": cutoff,
                    "final_open_time_ms": row["open_time_ms"],
                    "final_close_time_ms": row["close_time_ms"],
                    "last_price": row["close"],
                    "mark_price": row["close"],
                    "index_price": row["close"],
                    "bid_price": row["close"],
                    "bid_qty": "0",
                    "ask_price": row["close"],
                    "ask_qty": "0",
                    "spread_bps": "0",
                    "top_book_notional": str(liquidity_proxy),
                    "last_mark_bps": "0",
                    "funding_rate": "0",
                    "basis_percent": "0",
                    "book_time_ms": cutoff,
                    "premium_time_ms": cutoff,
                    "book_age_ms": 0,
                    "premium_age_ms": 0,
                }
            )
        candle_rows = (
            tuple(row for symbol in symbols for row in candles[symbol]) if not cycles else ()
        )
        cycles.append(CollectionCycle(cutoff, candle_rows, tuple(execution), {}))
    return tuple(cycles)


async def fetch_historical_candles(
    *,
    client: BinanceHttpClient,
    symbols: Sequence[str],
    first_open_time_ms: int,
    end_time_ms: int,
    concurrency: int = 4,
) -> Mapping[str, tuple[dict[str, Any], ...]]:
    if first_open_time_ms % MINUTE_MS or end_time_ms % MINUTE_MS:
        raise ValueError("historical boundaries must be minute-aligned")
    if end_time_ms <= first_open_time_ms or concurrency <= 0:
        raise ValueError("historical range and concurrency must be positive")
    semaphore = asyncio.Semaphore(concurrency)

    async def one(symbol: str) -> tuple[str, tuple[dict[str, Any], ...]]:
        rows: list[dict[str, Any]] = []
        cursor = first_open_time_ms
        while cursor < end_time_ms:
            async with semaphore:
                payload = await client.get_json(
                    "/fapi/v1/klines",
                    documented_weight=2,
                    params={
                        "symbol": symbol,
                        "interval": "1m",
                        "startTime": cursor,
                        "endTime": end_time_ms - 1,
                        "limit": 499,
                    },
                    deadline=BatchDeadline.after(30),
                )
            page = parse_historical_klines(payload, symbol=symbol)
            if int(page[0]["open_time_ms"]) != cursor:
                raise ContractError(f"{symbol} historical page starts after requested cursor")
            rows.extend(page)
            cursor = int(page[-1]["open_time_ms"]) + MINUTE_MS
        expected = (end_time_ms - first_open_time_ms) // MINUTE_MS
        if len(rows) != expected or int(rows[-1]["close_time_ms"]) + 1 != end_time_ms:
            raise ContractError(f"{symbol} historical coverage is incomplete")
        return symbol, tuple(rows)

    tasks = [asyncio.create_task(one(symbol)) for symbol in symbols]
    try:
        pairs = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return dict(pairs)


def _index_payload(payload: Any, name: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(payload, list):
        raise ContractError(f"{name} response must be an array")
    indexed: dict[str, Mapping[str, Any]] = {}
    for raw in payload:
        if not isinstance(raw, dict) or not isinstance(raw.get("symbol"), str):
            continue
        symbol = raw["symbol"]
        if symbol in indexed:
            raise ContractError(f"{name} contains duplicate symbols")
        indexed[symbol] = raw
    return indexed


def _decimal(value: Any, field: str, *, allow_zero: bool = False, signed: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ContractError(f"{field} must be a decimal string")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ContractError(f"{field} is invalid") from exc
    if not parsed.is_finite() or (not signed and (parsed < 0 if allow_zero else parsed <= 0)):
        raise ContractError(f"{field} is outside its domain")
    return parsed


def _strict_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError(f"{field} must be an integer")
    return int(value)


def _json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
