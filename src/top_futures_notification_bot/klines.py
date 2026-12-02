"""Binance 1m kline collection and strict 65-candle contract."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from typing import Any

from .binance_http import (
    BatchDeadline,
    BatchDeadlineExceeded,
    BinanceHttpClient,
    IpBanned,
    RateLimited,
)
from .domain import DomainValidationError, ReasonCode, Result, parse_decimal, parse_timestamp_ms
from .weight import WeightBudgetExceeded

MINUTE_MS = 60_000
KLINE_COUNT = 65


@dataclass(frozen=True, slots=True)
class Candle:
    open_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    close_time_ms: int
    quote_volume: Decimal
    trade_count: int


class KlineContractError(ValueError):
    def __init__(self, reason: ReasonCode, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def parse_kline_series(payload: Any, *, as_of_ms: int) -> tuple[Candle, ...]:
    """Parse exactly 65 closed, contiguous one-minute Binance tuples."""

    if not isinstance(payload, list) or len(payload) != KLINE_COUNT:
        raise KlineContractError(
            ReasonCode.INSUFFICIENT_CANDLE_HISTORY, "expected exactly 65 candles"
        )
    candles = tuple(_parse_candle(raw) for raw in payload)
    opens = [candle.open_time_ms for candle in candles]
    if len(set(opens)) != len(opens):
        raise KlineContractError(ReasonCode.DUPLICATE_OPEN_TIME, "duplicate candle open time")
    for previous, current in pairwise(candles):
        if current.open_time_ms - previous.open_time_ms != MINUTE_MS:
            raise KlineContractError(ReasonCode.CANDLE_GAP, "candles are not minute-contiguous")
    expected_first = as_of_ms - KLINE_COUNT * MINUTE_MS
    if (
        candles[0].open_time_ms != expected_first
        or candles[-1].open_time_ms != as_of_ms - MINUTE_MS
    ):
        raise KlineContractError(
            ReasonCode.FUTURE_OR_OPEN_CANDLE, "series does not end at the last closed minute"
        )
    if any(candle.close_time_ms >= as_of_ms for candle in candles):
        raise KlineContractError(ReasonCode.FUTURE_OR_OPEN_CANDLE, "series contains open candle")
    return candles


def _parse_candle(raw: Any) -> Candle:
    if not isinstance(raw, list) or len(raw) != 12:
        raise KlineContractError(ReasonCode.INVALID_OHLC, "kline must contain exactly 12 fields")
    try:
        open_time = parse_timestamp_ms(raw[0], field_name="kline.openTime")
        close_time = parse_timestamp_ms(raw[6], field_name="kline.closeTime")
        values = tuple(
            parse_decimal(raw[index], field_name=f"kline[{index}]") for index in range(1, 5)
        )
        quote_volume = parse_decimal(raw[7], field_name="kline.quoteVolume")
    except DomainValidationError as exc:
        raise KlineContractError(ReasonCode.INVALID_OHLC, str(exc)) from exc
    open_price, high, low, close = values
    if low <= 0:
        raise KlineContractError(ReasonCode.INVALID_LOW, "candle low must be positive")
    if (
        open_price <= 0
        or high <= 0
        or close <= 0
        or low > min(open_price, close)
        or high < max(open_price, close)
    ):
        raise KlineContractError(ReasonCode.INVALID_OHLC, "inconsistent OHLC")
    if open_time % MINUTE_MS != 0 or close_time != open_time + MINUTE_MS - 1:
        raise KlineContractError(ReasonCode.CANDLE_GAP, "invalid minute alignment")
    if quote_volume < 0:
        raise KlineContractError(ReasonCode.INVALID_OHLC, "negative quote volume")
    trades = raw[8]
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < 0:
        raise KlineContractError(ReasonCode.INVALID_OHLC, "invalid trade count")
    return Candle(open_time, open_price, high, low, close, close_time, quote_volume, trades)


class KlineCollector:
    """Bounded fan-out collector using the shared Binance client/deadline."""

    def __init__(self, *, client: BinanceHttpClient, concurrency: int, batch_size: int) -> None:
        if concurrency <= 0 or batch_size <= 0:
            raise ValueError("concurrency and batch size must be positive")
        self._client = client
        self._concurrency = concurrency
        self._batch_size = batch_size

    async def collect(
        self, symbols: Iterable[str], *, as_of_ms: int, deadline: BatchDeadline
    ) -> Mapping[str, Result[tuple[Candle, ...]]]:
        ordered = tuple(symbols)
        results: dict[str, Result[tuple[Candle, ...]]] = {}
        semaphore = asyncio.Semaphore(self._concurrency)

        async def one(symbol: str) -> tuple[str, Result[tuple[Candle, ...]]]:
            async with semaphore:
                try:
                    payload = await self._client.get_json(
                        "/fapi/v1/klines",
                        documented_weight=1,
                        params={
                            "symbol": symbol,
                            "interval": "1m",
                            "limit": KLINE_COUNT,
                            "endTime": as_of_ms - 1,
                        },
                        deadline=deadline,
                    )
                    return symbol, Result.success(parse_kline_series(payload, as_of_ms=as_of_ms))
                except KlineContractError as exc:
                    return symbol, Result.failure(exc.reason, str(exc))
                except (BatchDeadlineExceeded, IpBanned, RateLimited, WeightBudgetExceeded):
                    raise
                except Exception as exc:
                    return symbol, Result.failure(
                        ReasonCode.KLINE_REQUEST_FAILED, type(exc).__name__
                    )

        for offset in range(0, len(ordered), self._batch_size):
            tasks = [
                asyncio.create_task(one(symbol))
                for symbol in ordered[offset : offset + self._batch_size]
            ]
            try:
                pairs = await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            results.update(pairs)
        return results
