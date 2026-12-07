"""REST-first one-minute closed-candle scanner for production trend alerts."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from .binance_http import BatchDeadline, BinanceHttpClient
from .breakout_alert import BreakoutAlerts
from .long_trend import HISTORY_MINUTES, SCAN_MS, LongTrendAlerts
from .premium import parse_funding_intervals
from .rapid_alerting import ResourceArbiter
from .trend_features import TrendCandle
from .trend_runtime import TrendRuntime
from .trend_verifier import TrendExecutionEvidence

MINUTE_MS = 60_000
LOGGER = logging.getLogger("top_futures_notification_bot")


class TrendMarketData:
    def __init__(
        self,
        *,
        client: BinanceHttpClient,
        arbiter: ResourceArbiter,
        now_ms: Callable[[], int],
        concurrency: int,
    ) -> None:
        self.client, self.arbiter, self.now_ms = client, arbiter, now_ms
        self.concurrency = max(1, min(concurrency, 8))
        self.universe: set[str] = set()
        self.tick_sizes: dict[str, Decimal] = {}
        self.funding_intervals: dict[str, int] = {}
        self._funding_refresh_ms = 0
        self._funding_lock = asyncio.Lock()

    async def refresh_universe(self) -> None:
        payload = await self.client.get_json(
            "/fapi/v1/exchangeInfo", documented_weight=1, deadline=BatchDeadline.after(20)
        )
        symbols = payload.get("symbols") if isinstance(payload, dict) else None
        if not isinstance(symbols, list):
            raise ValueError("trend exchangeInfo contract is invalid")
        universe: set[str] = set()
        ticks: dict[str, Decimal] = {}
        for raw in symbols:
            if not isinstance(raw, dict):
                continue
            symbol = raw.get("symbol")
            if (
                not isinstance(symbol, str)
                or not symbol.isascii()
                or not symbol.isupper()
                or raw.get("quoteAsset") != "USDT"
                or raw.get("contractType") != "PERPETUAL"
                or raw.get("status") != "TRADING"
            ):
                continue
            filters = raw.get("filters")
            price_filter = next(
                (
                    item
                    for item in filters
                    if isinstance(item, dict) and item.get("filterType") == "PRICE_FILTER"
                ),
                None,
            ) if isinstance(filters, list) else None
            try:
                if not isinstance(price_filter, dict):
                    continue
                tick = Decimal(str(price_filter["tickSize"]))
            except (KeyError, TypeError, InvalidOperation):
                continue
            if not tick.is_finite() or tick <= 0:
                continue
            if symbol in {"BTCUSDT", "ETHUSDT"}:
                continue
            universe.add(symbol)
            ticks[symbol] = tick
        if not universe:
            raise ValueError("trend universe is empty")
        self.universe.clear()
        self.universe.update(universe)
        self.tick_sizes.clear()
        self.tick_sizes.update(ticks)

    async def candles(self, symbol: str, evaluation_time_ms: int) -> Sequence[TrendCandle]:
        end_time = evaluation_time_ms - 1
        payload = await self.client.get_json(
            "/fapi/v1/klines",
            documented_weight=1,
            params={"symbol": symbol, "interval": "1m", "limit": 75, "endTime": end_time},
            deadline=BatchDeadline.after(10),
        )
        return _parse_klines(symbol, payload, evaluation_time_ms=evaluation_time_ms)

    async def execution(self, symbol: str) -> TrendExecutionEvidence:
        if self.now_ms() - self._funding_refresh_ms >= 30 * MINUTE_MS:
            async with self._funding_lock:
                if self.now_ms() - self._funding_refresh_ms >= 30 * MINUTE_MS:
                    funding_payload = await self.client.get_json(
                        "/fapi/v1/fundingInfo",
                        documented_weight=0,
                        params=None,
                        deadline=BatchDeadline.after(8),
                    )
                    self.funding_intervals.clear()
                    self.funding_intervals.update(parse_funding_intervals(funding_payload))
                    self._funding_refresh_ms = self.now_ms()
        deadline = BatchDeadline.after(8)
        book, premium = await asyncio.gather(
            self.client.get_json(
                "/fapi/v1/ticker/bookTicker",
                documented_weight=2,
                params={"symbol": symbol},
                deadline=deadline,
            ),
            self.client.get_json(
                "/fapi/v1/premiumIndex",
                documented_weight=1,
                params={"symbol": symbol},
                deadline=deadline,
            ),
        )
        if not isinstance(book, dict) or not isinstance(premium, dict):
            raise ValueError("trend execution contract is invalid")
        bid, ask = float(book["bidPrice"]), float(book["askPrice"])
        bid_qty, ask_qty = float(book["bidQty"]), float(book["askQty"])
        mark = float(premium["markPrice"])
        funding_rate = float(premium["lastFundingRate"]) * 100
        next_funding = int(premium["nextFundingTime"])
        last = (bid + ask) / 2
        event_time = max(int(book.get("time", 0)), int(premium.get("time", 0)))
        return TrendExecutionEvidence(
            last_price=last,
            mark_price=mark,
            bid_price=bid,
            ask_price=ask,
            spread_bps=(ask - bid) / last * 10_000,
            top_book_notional=min(bid * bid_qty, ask * ask_qty),
            age_ms=max(0, self.now_ms() - event_time),
            funding_rate_percent=funding_rate,
            funding_interval_hours=self.funding_intervals.get(symbol, 8),
            next_funding_time_ms=next_funding,
        )


def _parse_klines(
    symbol: str, payload: Any, *, evaluation_time_ms: int
) -> tuple[TrendCandle, ...]:
    if not isinstance(payload, list):
        raise ValueError("trend klines contract is invalid")
    result: list[TrendCandle] = []
    try:
        for row in payload:
            if not isinstance(row, list) or len(row) < 9:
                raise ValueError("trend kline row is invalid")
            opened, closed = int(row[0]), int(row[6])
            if closed >= evaluation_time_ms:
                continue
            result.append(
                TrendCandle(
                    symbol=symbol,
                    open_time_ms=opened,
                    close_time_ms=closed,
                    open=Decimal(str(row[1])),
                    high=Decimal(str(row[2])),
                    low=Decimal(str(row[3])),
                    close=Decimal(str(row[4])),
                    quote_volume=Decimal(str(row[7])),
                    trade_count=int(row[8]),
                    is_closed=True,
                    source_event_time_ms=closed,
                )
            )
    except (IndexError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError("trend kline row is invalid") from exc
    return tuple(result)


def _frame(candle: TrendCandle) -> dict[str, Any]:
    return {
        "E": candle.close_time_ms,
        "s": candle.symbol,
        "k": {
            "i": "1m",
            "x": True,
            "t": candle.open_time_ms,
            "T": candle.close_time_ms,
            "o": str(candle.open),
            "h": str(candle.high),
            "l": str(candle.low),
            "c": str(candle.close),
            "q": str(candle.quote_volume),
            "n": candle.trade_count,
        },
    }


class TrendRestScanner:
    def __init__(
        self,
        *,
        data: TrendMarketData,
        runtime: TrendRuntime,
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        grace_seconds: int = 3,
        long_trend: LongTrendAlerts | None = None,
        breakout: BreakoutAlerts | None = None,
    ) -> None:
        self.data, self.runtime, self.now_ms = data, runtime, now_ms
        self.grace_seconds = grace_seconds
        self.long_trend = long_trend
        self.breakout = breakout
        self._long_history: dict[str, deque[TrendCandle]] = {}
        self.generation = 1
        self._last_open: dict[str, int] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_universe_refresh_ms = 0
        runtime.reset_generation(self.generation)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="trend-rest-scanner")

    async def run(self) -> None:
        while not self._stop.is_set():
            now = self.now_ms()
            next_scan = ((now // MINUTE_MS) + 1) * MINUTE_MS + self.grace_seconds * 1000
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=max(0, (next_scan - now) / 1000))
            if self._stop.is_set():
                break
            try:
                await self.scan_once(((self.now_ms() // MINUTE_MS)) * MINUTE_MS)
            except Exception as exc:
                LOGGER.warning("trend_scan_failed error_type=%s", type(exc).__name__)

    async def scan_once(self, evaluation_time_ms: int) -> None:
        if evaluation_time_ms - self._last_universe_refresh_ms >= 30 * MINUTE_MS:
            await self.data.refresh_universe()
            self._last_universe_refresh_ms = evaluation_time_ms
            self._long_history = {
                symbol: history for symbol, history in self._long_history.items()
                if symbol in self.data.universe
            }
        semaphore = asyncio.Semaphore(self.data.concurrency)

        async def scan_symbol(symbol: str) -> None:
            async with semaphore, self.data.arbiter.background_slot() as allowed:
                if not allowed:
                    return
                candles = await self.data.candles(symbol, evaluation_time_ms)
            previous = self._last_open.get(symbol)
            pending = candles if previous is None else tuple(
                item for item in candles if item.open_time_ms > previous
            )
            for candle in pending:
                await self.runtime.on_frame(_frame(candle))
            if candles:
                self._last_open[symbol] = candles[-1].open_time_ms
            if pending and self.breakout is not None:
                await self.breakout.evaluate(tuple(candles), evaluation_time_ms)
            if self.long_trend is not None:
                history = self._long_history.setdefault(symbol, deque(maxlen=HISTORY_MINUTES))
                history.extend(pending)
                if evaluation_time_ms % SCAN_MS == 0:
                    await self.long_trend.evaluate(tuple(history), evaluation_time_ms)

        results = await asyncio.gather(
            *(scan_symbol(symbol) for symbol in sorted(self.data.universe)),
            return_exceptions=True,
        )
        failures = sum(isinstance(result, BaseException) for result in results)
        if failures:
            LOGGER.warning(
                "trend_symbol_scan_partial failures=%s universe=%s",
                failures,
                len(self.data.universe),
            )

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(self._task, timeout=timeout_seconds)
            self._task = None


class TrendProductionSubsystem:
    def __init__(self, runtime: TrendRuntime, scanner: TrendRestScanner) -> None:
        self.runtime, self.scanner = runtime, scanner

    def validate_composition(self, **kwargs: Any) -> None:
        self.runtime.validate_composition(**kwargs)

    async def start(self) -> None:
        await self.runtime.start()
        await self.scanner.start()

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        await self.scanner.shutdown(timeout_seconds)
        await self.runtime.shutdown(timeout_seconds)
