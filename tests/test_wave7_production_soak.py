from __future__ import annotations

import asyncio
import logging
import tempfile
import time
import tracemalloc
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from top_futures_notification_bot.binance_http import BinanceHttpClient, HttpResponse, IpBanCircuit
from top_futures_notification_bot.config import Settings
from top_futures_notification_bot.logging_utils import add_rotating_file_handler
from top_futures_notification_bot.orchestration import BatchOrchestrator, BatchOutcome
from top_futures_notification_bot.pipeline_adapter import (
    ConcretePipelineAdapter,
    PipelinePolicy,
    ProductionPipelineSources,
)
from top_futures_notification_bot.scheduler import Scheduler
from top_futures_notification_bot.state import ReportState
from top_futures_notification_bot.telegram import DeliveryResult
from top_futures_notification_bot.universe import ExchangeInfoCache
from top_futures_notification_bot.weight import RequestWeightGovernor

START = 1_800_000_000_000


class Clock:
    def __init__(self) -> None:
        self.ms = START

    def now_ms(self) -> int:
        return self.ms

    def seconds(self) -> float:
        return self.ms / 1000

    async def sleep(self, seconds: float) -> None:
        self.ms += int(seconds * 1000)
        await asyncio.sleep(0)


class Transport:
    request_timeout_seconds = 1.0

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.calls = 0
        self.weight = 0

    async def get(self, path: str, *, params=None) -> HttpResponse:  # type: ignore[no-untyped-def]
        self.calls += 1
        self.weight += 1
        cycle = max(0, (self.clock.ms - START) // 300_000)
        headers = {"X-MBX-USED-WEIGHT-1M": str(self.weight)}
        if path == "/fapi/v1/time":
            return HttpResponse(200, headers, {"serverTime": self.clock.ms})
        if path == "/fapi/v1/exchangeInfo":
            return HttpResponse(
                200,
                headers,
                {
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
                            "symbol": "SOLUSDT",
                            "quoteAsset": "USDT",
                            "contractType": "PERPETUAL",
                            "status": "TRADING",
                        },
                        {
                            "symbol": "BNBUSDT",
                            "quoteAsset": "USDT",
                            "contractType": "PERPETUAL",
                            "status": "TRADING",
                        },
                    ],
                },
            )
        if path == "/fapi/v1/ticker/24hr":
            if cycle in {37, 149}:
                return HttpResponse(429, {"Retry-After": "1"}, {})
            if cycle == 211:
                return HttpResponse(418, {"Retry-After": "60"}, {})
            quote = "100000000" if cycle % 48 == 0 and cycle < 288 else "0"
            return HttpResponse(
                200,
                headers,
                [
                    {"symbol": "SOLUSDT", "quoteVolume": quote, "closeTime": self.clock.ms},
                    {"symbol": "BNBUSDT", "quoteVolume": "0", "closeTime": self.clock.ms},
                ],
            )
        if path == "/fapi/v1/klines":
            as_of = int(params["endTime"]) + 1
            start = as_of - 65 * 60_000
            return HttpResponse(
                200,
                headers,
                [
                    [
                        start + index * 60_000,
                        "100",
                        "106" if index == 64 else "101",
                        "99",
                        "105" if index == 64 else "100",
                        "0",
                        start + (index + 1) * 60_000 - 1,
                        "20000",
                        50,
                        "0",
                        "0",
                        "0",
                    ]
                    for index in range(65)
                ],
            )
        if path == "/fapi/v1/ticker/bookTicker":
            book_time = self.clock.ms - 20_000 if cycle == 96 else self.clock.ms
            self.clock.ms += 1_000
            return HttpResponse(
                200,
                headers,
                [
                    {
                        "symbol": "SOLUSDT",
                        "bidPrice": "100",
                        "bidQty": "100",
                        "askPrice": "100.01",
                        "askQty": "100",
                        "time": book_time,
                    }
                ],
            )
        if path == "/fapi/v1/premiumIndex":
            premium_time = self.clock.ms
            self.clock.ms += 1_000
            return HttpResponse(
                200,
                headers,
                [
                    {
                        "symbol": "SOLUSDT",
                        "markPrice": "100",
                        "indexPrice": "99.9",
                        "lastFundingRate": "0.0001",
                        "time": premium_time,
                    }
                ],
            )
        if path == "/fapi/v1/fundingInfo":
            return HttpResponse(200, headers, [])
        if path == "/futures/data/openInterestHist":
            as_of = int(params["endTime"])
            current_time = as_of - 1 if cycle == 192 else as_of
            return HttpResponse(
                200,
                headers,
                [
                    {
                        "symbol": "SOLUSDT",
                        "sumOpenInterestValue": "100",
                        "timestamp": as_of - 300_000,
                    },
                    {
                        "symbol": "SOLUSDT",
                        "sumOpenInterestValue": "101",
                        "timestamp": current_time,
                    },
                ],
            )
        raise AssertionError(path)

    async def aclose(self) -> None:
        pass


class Delivery:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.calls = 0
        self.successful_asof: list[int] = []

    async def send(self, parts: tuple[str, ...], *, deadline) -> DeliveryResult:  # type: ignore[no-untyped-def]
        self.calls += 1
        cycle = max(0, (self.clock.ms - START) // 300_000)
        if cycle == 48:
            return DeliveryResult(False, 0, len(parts), 1, False, "INJECTED_PARTIAL")
        self.successful_asof.append(self.clock.ms // 300_000 * 300_000)
        return DeliveryResult(True, len(parts), len(parts))


class Admin:
    def __init__(self) -> None:
        self.codes: list[str] = []

    async def alert(self, *, code: str, detail: str, partial_parts: int = 0) -> None:
        self.codes.append(code)


class ProductionSoakTests(unittest.IsolatedAsyncioTestCase):
    async def test_d7_soak_production_sources_288_cycles_with_faults_and_bounds(self) -> None:
        clock = Clock()
        transport = Transport(clock)
        governor = RequestWeightGovernor(
            limit=2400,
            headroom=Decimal("0.25"),
            monotonic=clock.seconds,
            epoch_seconds=clock.seconds,
        )
        client = BinanceHttpClient(
            transport=transport,
            governor=governor,
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock.seconds),
            request_timeout_seconds=1.0,
        )
        settings = replace(
            Settings(),
            min_24h_quote_volume=Decimal("100"),
            request_timeout_seconds=Decimal("1"),
            batch_timeout_seconds=Decimal("5"),
            exchange_info_ttl_seconds=86_400,
        )
        sources = ProductionPipelineSources(
            client=client,
            governor=governor,
            exchange_cache=ExchangeInfoCache(ttl_seconds=86_400, monotonic=clock.seconds),
            settings=settings,
            now_ms=clock.now_ms,
        )
        pipeline = ConcretePipelineAdapter(
            sources=sources,
            policy=PipelinePolicy(
                Decimal("100000"), 200, Decimal("0"), minimum_kline_coverage=Decimal("0.90")
            ),
        )
        delivery = Delivery(clock)
        admin = Admin()
        state = ReportState()
        logger = logging.getLogger(f"soak-{id(self)}")
        logger.handlers.clear()
        logger.setLevel(logging.INFO)
        logger.propagate = False
        with tempfile.TemporaryDirectory() as directory:
            add_rotating_file_handler(
                logger,
                path=Path(directory) / "service.log",
                max_file_mb=1,
                backup_count=3,
                retention_days=3,
            )
            app = BatchOrchestrator(
                pipeline=pipeline,
                delivery=delivery,
                admin=admin,
                state=state,
                display_timezone="UTC",
                logger=logger,
            )
            scheduler = Scheduler(
                orchestrator=app,
                grace_seconds=10,
                batch_timeout_seconds=5,
                now_ms=clock.now_ms,
                sleep=clock.sleep,
            )
            baseline_tasks = len(asyncio.all_tasks())
            tracemalloc.start()
            before = tracemalloc.take_snapshot()
            started = time.perf_counter()
            outcomes = []
            for _ in range(288):
                outcomes.append(await scheduler.run_once_next_window())
            duration = time.perf_counter() - started
            after = tracemalloc.take_snapshot()
            tracemalloc.stop()
            growth = sum(stat.size_diff for stat in after.compare_to(before, "filename"))
            self.assertEqual(len(outcomes), 288)
            self.assertEqual(len(asyncio.all_tasks()), baseline_tasks)
            self.assertLess(growth, 5_000_000)
            self.assertLess(duration, 30)
            self.assertEqual(len(delivery.successful_asof), len(set(delivery.successful_asof)))
            self.assertEqual(dict(state.committed), {})
            self.assertIn(BatchOutcome.FAILED_TECHNICAL, outcomes)
            self.assertIn(BatchOutcome.FAILED_TELEGRAM, outcomes)
            self.assertIn(BatchOutcome.SUCCESS_REPORTED, outcomes)
            self.assertIn("BATCH_TECHNICAL", admin.codes)
            self.assertIn("TELEGRAM_PARTIAL", admin.codes)
            weight = await governor.snapshot()
            self.assertLessEqual(weight.used, weight.usable)
            files = list(Path(directory).glob("service.log*"))
            self.assertLessEqual(len(files), 4)
            self.assertTrue(all(path.stat().st_size <= 1_048_576 for path in files))
            for handler in logger.handlers:
                handler.close()
        await client.aclose()
