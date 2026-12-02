from __future__ import annotations

import asyncio
import unittest
from collections.abc import Mapping
from decimal import Decimal

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BatchDeadlineExceeded,
    BinanceHttpClient,
    HttpResponse,
    IpBanCircuit,
)
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.klines import (
    KlineCollector,
    KlineContractError,
    parse_kline_series,
)
from top_futures_notification_bot.weight import RequestWeightGovernor

from .kline_helpers import AS_OF_MS, raw_series
from .test_binance_http import MutableClock


class TrackingTransport:
    request_timeout_seconds = 5.0

    def __init__(self) -> None:
        self.active = 0
        self.maximum_active = 0
        self.requests: list[tuple[str, Mapping[str, str | int] | None]] = []

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        self.requests.append((path, params))
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        return HttpResponse(200, {}, raw_series())

    async def aclose(self) -> None:
        return None


class KlineParserTests(unittest.TestCase):
    def test_d3_kln_01_accepts_exact_continuous_65(self) -> None:
        candles = parse_kline_series(raw_series(), as_of_ms=AS_OF_MS)
        self.assertEqual(len(candles), 65)
        self.assertEqual(candles[-1].close_time_ms, AS_OF_MS - 1)

    def test_d3_kln_02_rejects_count_gap_duplicate_and_open(self) -> None:
        variants: list[tuple[list[list[object]], ReasonCode]] = []
        variants.append((raw_series(count=64), ReasonCode.INSUFFICIENT_CANDLE_HISTORY))
        variants.append((raw_series(count=66), ReasonCode.INSUFFICIENT_CANDLE_HISTORY))
        gap = raw_series()
        for row in gap[20:]:
            assert isinstance(row[0], int) and isinstance(row[6], int)
            row[0] += 60_000
            row[6] += 60_000
        variants.append((gap, ReasonCode.CANDLE_GAP))
        duplicate = raw_series()
        duplicate[20][0] = duplicate[19][0]
        duplicate[20][6] = duplicate[19][6]
        variants.append((duplicate, ReasonCode.DUPLICATE_OPEN_TIME))
        future = raw_series()
        for row in future:
            assert isinstance(row[0], int) and isinstance(row[6], int)
            row[0] += 60_000
            row[6] += 60_000
        variants.append((future, ReasonCode.FUTURE_OR_OPEN_CANDLE))
        for payload, reason in variants:
            with self.subTest(reason=reason), self.assertRaises(KlineContractError) as context:
                parse_kline_series(payload, as_of_ms=AS_OF_MS)
            self.assertEqual(context.exception.reason, reason)

    def test_d3_kln_04_rejects_invalid_values(self) -> None:
        cases = (
            (2, "99", ReasonCode.INVALID_OHLC),
            (3, "0", ReasonCode.INVALID_LOW),
            (7, "-1", ReasonCode.INVALID_OHLC),
            (8, -1, ReasonCode.INVALID_OHLC),
        )
        for field, value, reason in cases:
            payload = raw_series()
            payload[0][field] = value
            with self.subTest(field=field), self.assertRaises(KlineContractError) as context:
                parse_kline_series(payload, as_of_ms=AS_OF_MS)
            self.assertEqual(context.exception.reason, reason)

    def test_kline_tuple_requires_exactly_12_fields(self) -> None:
        for length in (11, 13):
            payload = raw_series()
            payload[0] = payload[0][:length] if length == 11 else [*payload[0], "extra"]
            with self.subTest(length=length), self.assertRaises(KlineContractError) as context:
                parse_kline_series(payload, as_of_ms=AS_OF_MS)
            self.assertEqual(context.exception.reason, ReasonCode.INVALID_OHLC)


class KlineCollectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_d3_fanout_uses_exact_params_and_handles_over_500(self) -> None:
        symbols = [f"S{index:03d}USDT" for index in range(501)]
        transport = TrackingTransport()
        clock = MutableClock()
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=2400, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        collector = KlineCollector(client=client, concurrency=8, batch_size=25)
        results = await collector.collect(
            symbols, as_of_ms=AS_OF_MS, deadline=BatchDeadline.after(50, monotonic=clock)
        )
        self.assertEqual(len(results), 501)
        self.assertTrue(all(result.is_success for result in results.values()))
        self.assertLessEqual(transport.maximum_active, 8)
        self.assertGreater(transport.maximum_active, 1)
        self.assertEqual(
            transport.requests[0][1],
            {"symbol": symbols[0], "interval": "1m", "limit": 65, "endTime": AS_OF_MS - 1},
        )

    async def test_batch_critical_deadline_propagates(self) -> None:
        clock = MutableClock()
        transport = TrackingTransport()
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        collector = KlineCollector(client=client, concurrency=2, batch_size=2)
        with self.assertRaises(BatchDeadlineExceeded):
            await collector.collect(
                ["BTCUSDT", "ETHUSDT"],
                as_of_ms=AS_OF_MS,
                deadline=BatchDeadline.after(1, monotonic=clock),
            )
        self.assertEqual(transport.requests, [])
