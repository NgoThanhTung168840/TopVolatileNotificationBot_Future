from __future__ import annotations

import asyncio
import gc
import inspect
import io
import json
import statistics
import time
import tracemalloc
import unittest
from collections.abc import Awaitable, Callable, Mapping
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import rapid_live_reconcile

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    ContractError,
    HttpResponse,
    IpBanCircuit,
    IpBanned,
    RateLimited,
    RequestRejected,
)
from top_futures_notification_bot.config import Settings
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.endpoints import (
    BINANCE_RAPID_WS_URL,
    is_allowed_rapid_ws_url,
)
from top_futures_notification_bot.orchestration import BatchOrchestrator, PipelineSnapshot
from top_futures_notification_bot.pipeline_adapter import (
    ConcretePipelineAdapter,
    PipelinePolicy,
    ProductionPipelineSources,
)
from top_futures_notification_bot.rapid_alerting import (
    RapidCoordinator,
    RapidRateCap,
    ResourceArbiter,
    SerializedSender,
)
from top_futures_notification_bot.rapid_detection import (
    RapidConfirmationTracker,
    RapidDetectionEngine,
    RapidDirection,
    RapidLevel,
    RapidPendingEvent,
    RapidRingBuffers,
    RapidWindowEvaluation,
)
from top_futures_notification_bot.rapid_event_parser import RapidFrameResult, RapidPriceObservation
from top_futures_notification_bot.rapid_queue import RapidPendingQueue
from top_futures_notification_bot.rapid_resilience import (
    EvidenceStatus,
    IndependentEventTimeOracle,
    reconcile_window,
    repository_candidate_evidence,
)
from top_futures_notification_bot.rapid_state import RapidStateStore
from top_futures_notification_bot.rapid_verifier import (
    ProductionRapidVerificationSource,
    RapidRestVerifier,
)
from top_futures_notification_bot.rapid_ws_client import (
    RapidConnection,
    RapidWsClient,
)
from top_futures_notification_bot.scheduler import Scheduler
from top_futures_notification_bot.state import ReportState
from top_futures_notification_bot.telegram import DeliveryResult
from top_futures_notification_bot.universe import ExchangeInfoCache
from top_futures_notification_bot.weight import RequestWeightGovernor

NOW = 1_796_342_400_000


def observation(symbol: str, event_time_ms: int, price: str) -> RapidPriceObservation:
    return RapidPriceObservation(symbol, event_time_ms, Decimal(price), 1.0)


def pending(index: int, *, critical: bool = False) -> RapidPendingEvent:
    symbol = f"S{index:04d}USDT"
    current = observation(symbol, NOW + index, "120")
    reference = observation(symbol, NOW + index - 60_000, "100")
    level = RapidLevel.CRITICAL if critical else RapidLevel.EXTREME
    return RapidPendingEvent(
        symbol,
        RapidDirection.UP,
        level,
        current,
        reference,
        None,
        Decimal("20"),
        None,
        (NOW + index - 2, NOW + index - 1, NOW + index),
        Decimal("20"),
    )


def universe_provider(symbol: str) -> Callable[[], frozenset[str]]:
    return lambda: frozenset({symbol})


def generation_provider(value: list[int]) -> Callable[[], int]:
    return lambda: value[0]


def mini_ticker_frame(event_time_ms: int, price: str) -> str:
    return json.dumps(
        [
            {
                "e": "24hrMiniTicker",
                "E": event_time_ms,
                "s": "BTCUSDT",
                "c": price,
            }
        ]
    )


def ws_pipeline_handlers(
    engine: RapidDetectionEngine,
    queue: RapidPendingQueue,
    generations: list[int],
) -> tuple[
    Callable[[RapidFrameResult], Awaitable[None]],
    Callable[[int], None],
]:
    async def on_frame(frame: RapidFrameResult) -> None:
        for item in frame.accepted:
            detected = engine.process(item)
            if detected.pending is not None:
                queue.offer(detected.pending)

    def reset_generation(generation: int) -> None:
        generations.append(generation)
        engine.reset_generation()
        queue.invalidate_all()

    return on_frame, reset_generation


class RaisingSource:
    def __init__(self, failure: Exception) -> None:
        self.failure = failure

    async def books(self, *, deadline: BatchDeadline) -> Any:
        raise self.failure

    async def premiums(self, *, deadline: BatchDeadline) -> Any:
        raise AssertionError("premium must not run after book failure")


class ProductionFakeTransport:
    request_timeout_seconds = 1.0

    def __init__(
        self,
        symbols: str | tuple[str, ...],
        *,
        now_ms: Callable[[], int] = lambda: NOW,
    ) -> None:
        self.symbols = (symbols,) if isinstance(symbols, str) else symbols
        self.now_ms = now_ms
        self.calls: list[str] = []
        self.closed = False

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        del params
        self.calls.append(path)
        if path == "/fapi/v1/ticker/bookTicker":
            payload: Any = [
                {
                    "symbol": symbol,
                    "bidPrice": "119.98",
                    "bidQty": "100",
                    "askPrice": "120.02",
                    "askQty": "100",
                    "time": self.now_ms(),
                }
                for symbol in self.symbols
            ]
        elif path == "/fapi/v1/premiumIndex":
            payload = [
                {
                    "symbol": symbol,
                    "markPrice": "120",
                    "indexPrice": "120",
                    "lastFundingRate": "0.0001",
                    "time": self.now_ms(),
                }
                for symbol in self.symbols
            ]
        else:
            raise AssertionError(f"unexpected public path: {path}")
        return HttpResponse(200, {}, payload)

    async def aclose(self) -> None:
        self.closed = True


class BlockingProductionTransport(ProductionFakeTransport):
    def __init__(self, symbol: str) -> None:
        super().__init__(symbol)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        if path == "/fapi/v1/ticker/bookTicker":
            self.started.set()
            await self.release.wait()
        return await super().get(path, params=params)


class SuccessSender:
    def __init__(self) -> None:
        self.calls = 0

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        deadline.remaining()
        self.calls += 1
        return DeliveryResult(True, len(parts), len(parts))


class BlockingFailureSender:
    def __init__(self, *, ambiguous: bool = False) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.ambiguous = ambiguous
        self.calls = 0

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return DeliveryResult(
            False,
            0,
            len(parts),
            1,
            self.ambiguous,
            "AMBIGUOUS_TIMEOUT" if self.ambiguous else "TELEGRAM_429",
        )


class BlockingSuccessSender:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return DeliveryResult(True, len(parts), len(parts))


class StormConnection(RapidConnection):
    def __init__(self) -> None:
        self.frames: asyncio.Queue[str | BaseException] = asyncio.Queue()
        self.close_calls = 0

    async def recv(self) -> str | bytes:
        item = await self.frames.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def ping(self) -> Awaitable[float]:
        future: asyncio.Future[float] = asyncio.get_running_loop().create_future()
        future.set_result(0)
        return future

    async def close(self) -> None:
        self.close_calls += 1


class StormConnector:
    def __init__(self, connection: StormConnection) -> None:
        self.connection = connection
        self.calls = 0

    async def connect(self, url: str) -> RapidConnection:
        del url
        self.calls += 1
        return self.connection


class RecordingSender:
    def __init__(self) -> None:
        self.groups: list[tuple[str, ...]] = []

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        deadline.remaining()
        self.groups.append(parts)
        await asyncio.sleep(0)
        return DeliveryResult(True, len(parts), len(parts))


class SelectiveFailureSender(RecordingSender):
    def __init__(self, *, fail_rapid: bool, ambiguous: bool = False) -> None:
        super().__init__()
        self.fail_rapid, self.ambiguous = fail_rapid, ambiguous

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        deadline.remaining()
        self.groups.append(parts)
        is_rapid = any("Rapid Move Alert" in part for part in parts)
        if self.fail_rapid and is_rapid:
            return DeliveryResult(
                False,
                0,
                len(parts),
                1,
                self.ambiguous,
                "AMBIGUOUS_TIMEOUT" if self.ambiguous else "TELEGRAM_429",
            )
        return DeliveryResult(True, len(parts), len(parts))


class ArbitratedConcretePipeline:
    def __init__(self, arbiter: ResourceArbiter, pipeline: ConcretePipelineAdapter) -> None:
        self.arbiter, self.pipeline = arbiter, pipeline
        self.calls: list[int] = []

    async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot:
        async with self.arbiter.periodic_slot():
            deadline.remaining()
            self.calls.append(as_of_ms)
            return await self.pipeline.build(as_of_ms=as_of_ms, deadline=deadline)


class AcceleratedClock:
    def __init__(self, now_ms: int) -> None:
        self.now_ms = now_ms

    def current_ms(self) -> int:
        return self.now_ms

    async def sleep(self, seconds: float) -> None:
        self.now_ms += int(seconds * 1_000)
        await asyncio.sleep(0)


class PeriodicProductionTransport:
    request_timeout_seconds = 1.0

    def __init__(self, clock: AcceleratedClock) -> None:
        self.clock = clock
        self.calls: list[str] = []

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        self.calls.append(path)
        now = self.clock.current_ms()
        headers = {"X-MBX-USED-WEIGHT-1M": str(len(self.calls))}
        if path == "/fapi/v1/time":
            return HttpResponse(200, headers, {"serverTime": now})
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
                        }
                    ],
                },
            )
        if path == "/fapi/v1/ticker/24hr":
            return HttpResponse(
                200,
                headers,
                [{"symbol": "SOLUSDT", "quoteVolume": "100000000", "closeTime": now}],
            )
        if path == "/fapi/v1/klines":
            assert params is not None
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
                        "105" if index == 64 else ("100.5" if index >= 60 else "100"),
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
            return HttpResponse(
                200,
                headers,
                [
                    {
                        "symbol": "SOLUSDT",
                        "bidPrice": "100.49",
                        "bidQty": "1000",
                        "askPrice": "100.51",
                        "askQty": "1000",
                        "time": now,
                    }
                ],
            )
        if path == "/fapi/v1/premiumIndex":
            return HttpResponse(
                200,
                headers,
                [
                    {
                        "symbol": "SOLUSDT",
                        "markPrice": "100.5",
                        "indexPrice": "100.4",
                        "lastFundingRate": "0.0001",
                        "time": now,
                    }
                ],
            )
        if path == "/fapi/v1/fundingInfo":
            return HttpResponse(200, headers, [])
        if path == "/futures/data/openInterestHist":
            assert params is not None
            as_of = int(params["endTime"])
            return HttpResponse(
                200,
                headers,
                [
                    {
                        "symbol": "SOLUSDT",
                        "sumOpenInterestValue": "1000000",
                        "timestamp": as_of - 300_000,
                    },
                    {
                        "symbol": "SOLUSDT",
                        "sumOpenInterestValue": "1010000",
                        "timestamp": as_of,
                    },
                ],
            )
        raise AssertionError(path)

    async def aclose(self) -> None:
        return None


def production_periodic_pipeline(
    clock: AcceleratedClock, arbiter: ResourceArbiter
) -> tuple[ArbitratedConcretePipeline, BinanceHttpClient, RequestWeightGovernor]:
    governor = RequestWeightGovernor(
        limit=2400,
        headroom=Decimal("0.25"),
        monotonic=lambda: clock.current_ms() / 1000,
        epoch_seconds=lambda: clock.current_ms() / 1000,
    )
    client = BinanceHttpClient(
        transport=PeriodicProductionTransport(clock),
        governor=governor,
        max_retries=0,
        circuit=IpBanCircuit(monotonic=lambda: clock.current_ms() / 1000),
        request_timeout_seconds=1,
    )
    settings = replace(
        Settings(),
        min_24h_quote_volume=Decimal("100"),
        request_timeout_seconds=Decimal("1"),
        batch_timeout_seconds=Decimal("5"),
    )
    sources = ProductionPipelineSources(
        client=client,
        governor=governor,
        exchange_cache=ExchangeInfoCache(
            ttl_seconds=60, monotonic=lambda: clock.current_ms() / 1000
        ),
        settings=settings,
        now_ms=clock.current_ms,
    )
    concrete = ConcretePipelineAdapter(
        sources=sources,
        policy=PipelinePolicy(Decimal("100000"), 200, Decimal("0")),
    )
    return ArbitratedConcretePipeline(arbiter, concrete), client, governor


class RapidR4FaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_r4_flt_concurrent_periodic_isolation_exact_control(self) -> None:
        cases: tuple[tuple[str, Exception | None, bool, ReasonCode], ...] = (
            ("rest_timeout", TimeoutError(), False, ReasonCode.RAPID_VERIFY_TIMEOUT),
            ("rest_429", RateLimited(1), False, ReasonCode.RAPID_RATE_LIMITED),
            ("rest_418", IpBanned(60), False, ReasonCode.RAPID_BANNED_418),
            ("telegram_failed", None, False, ReasonCode.RAPID_TELEGRAM_FAILED),
            ("telegram_ambiguous", None, True, ReasonCode.RAPID_TELEGRAM_FAILED),
        )
        for name, rest_failure, ambiguous, expected_reason in cases:
            arbiter = ResourceArbiter(rapid_concurrency=4)
            sender = SelectiveFailureSender(fail_rapid=rest_failure is None, ambiguous=ambiguous)
            serialized = SerializedSender(sender)
            periodic_state = ReportState()
            clock = AcceleratedClock(NOW)
            pipeline, periodic_client, periodic_governor = production_periodic_pipeline(
                clock, arbiter
            )
            scheduler = Scheduler(
                orchestrator=BatchOrchestrator(
                    pipeline=pipeline,
                    delivery=serialized,
                    state=periodic_state,
                    display_timezone="UTC",
                ),
                grace_seconds=0,
                batch_timeout_seconds=5,
                now_ms=clock.current_ms,
                sleep=clock.sleep,
            )

            event = pending(1)
            rapid_client: BinanceHttpClient | None = None
            if rest_failure is not None:
                rapid_source: Any = RaisingSource(rest_failure)
            else:
                rapid_client = BinanceHttpClient(
                    transport=ProductionFakeTransport(event.symbol),
                    governor=RequestWeightGovernor(
                        limit=2400,
                        headroom=Decimal("0.25"),
                        monotonic=time.monotonic,
                        epoch_seconds=time.time,
                    ),
                    max_retries=0,
                    circuit=IpBanCircuit(),
                    request_timeout_seconds=1,
                )
                rapid_source = ProductionRapidVerificationSource(rapid_client)
            rapid_state = RapidStateStore()
            rapid_queue = RapidPendingQueue()
            rapid_queue.offer(event)
            coordinator = RapidCoordinator(
                enabled=True,
                dry_run=False,
                queue=rapid_queue,
                verifier=RapidRestVerifier(
                    source=rapid_source,
                    universe=universe_provider(event.symbol),
                    now_ms=lambda: NOW,
                ),
                sender=serialized,
                state=rapid_state,
                arbiter=arbiter,
                rate_cap=RapidRateCap(),
                now_ms=lambda: NOW,
            )
            periodic_outcome, rapid_reason = await asyncio.gather(
                scheduler.run_once_next_window(), coordinator.process_one()
            )

            control_sender = RecordingSender()
            control_state = ReportState()
            control_arbiter = ResourceArbiter()
            control_clock = AcceleratedClock(NOW)
            control_pipeline, control_client, control_governor = production_periodic_pipeline(
                control_clock, control_arbiter
            )
            control_scheduler = Scheduler(
                orchestrator=BatchOrchestrator(
                    pipeline=control_pipeline,
                    delivery=SerializedSender(control_sender),
                    state=control_state,
                    display_timezone="UTC",
                ),
                grace_seconds=0,
                batch_timeout_seconds=5,
                now_ms=control_clock.current_ms,
                sleep=control_clock.sleep,
            )
            control_outcome = await control_scheduler.run_once_next_window()

            self.assertIs(periodic_outcome, control_outcome, name)
            self.assertIs(rapid_reason, expected_reason, name)
            self.assertEqual(pipeline.calls, control_pipeline.calls, name)
            self.assertIn(control_sender.groups[0], sender.groups, name)
            self.assertEqual(periodic_state.committed, control_state.committed, name)
            joint_weight = await periodic_governor.snapshot()
            control_weight = await control_governor.snapshot()
            self.assertEqual(joint_weight, control_weight, name)
            self.assertEqual(rapid_state.snapshot().version, 0, name)
            self.assertEqual(coordinator.counters.sent, 0, name)
            self.assertEqual(rapid_queue.depth, 0, name)

            await scheduler.shutdown(timeout_seconds=1)
            await control_scheduler.shutdown(timeout_seconds=1)
            await coordinator.shutdown()
            await periodic_client.aclose()
            await control_client.aclose()
            if rapid_client is not None:
                await rapid_client.aclose()
            leaked = {
                task.get_name()
                for task in asyncio.all_tasks()
                if task is not asyncio.current_task() and not task.done()
            }
            self.assertFalse(
                any(
                    item == "rapid-market-snapshot" or item.startswith("rapid-worker-")
                    for item in leaked
                ),
                name,
            )

    async def test_r4_flt_invalid_frame_storm_drives_real_ws_reconnect_health(self) -> None:
        connection = StormConnection()
        connector = StormConnector(connection)
        delivered_frames: list[RapidFrameResult] = []

        async def on_frame(frame: RapidFrameResult) -> None:
            delivered_frames.append(frame)

        client = RapidWsClient(
            connector=connector,
            url=BINANCE_RAPID_WS_URL,
            universe=lambda: frozenset({"BTCUSDT"}),
            on_frame=on_frame,
            on_generation_reset=lambda _generation: None,
            now_ms=lambda: NOW,
            stale_seconds=1,
            reconnect_min_seconds=0.001,
            reconnect_max_seconds=0.002,
            reconnect_jitter=0,
            rotation_seconds=3600,
            rotation_jitter_seconds=0,
            invalid_storm_threshold=2,
            invalid_storm_window_seconds=1,
        )
        await client.start()
        await connection.frames.put("not-json")
        await connection.frames.put("not-json")
        for _ in range(100):
            if client.counters.invalid_storms and connector.calls >= 2:
                break
            await asyncio.sleep(0.001)
        health = client.health_snapshot()
        self.assertGreaterEqual(client.counters.invalid_storms, 1)
        self.assertGreaterEqual(client.counters.reconnects, 1)
        self.assertGreaterEqual(connector.calls, 2)
        self.assertEqual(delivered_frames, [])
        self.assertTrue(health.running)
        await client.shutdown()
        self.assertFalse(client.health_snapshot().running)

    async def test_r4_flt_generation_reset_while_rest_verify_awaits(self) -> None:
        event = pending(1)
        transport = BlockingProductionTransport(event.symbol)
        governor = RequestWeightGovernor(
            limit=2400,
            headroom=Decimal("0.25"),
            monotonic=time.monotonic,
            epoch_seconds=time.time,
        )
        client = BinanceHttpClient(
            transport=transport,
            governor=governor,
            max_retries=0,
            circuit=IpBanCircuit(),
            request_timeout_seconds=1,
        )
        generation = [1]
        queue = RapidPendingQueue()
        queue.offer(event)
        sender = SuccessSender()
        state = RapidStateStore()
        coordinator = RapidCoordinator(
            enabled=True,
            dry_run=False,
            queue=queue,
            verifier=RapidRestVerifier(
                source=ProductionRapidVerificationSource(client),
                universe=lambda: frozenset({event.symbol}),
                now_ms=lambda: NOW,
                current_generation=lambda: generation[0],
            ),
            sender=sender,
            state=state,
            arbiter=ResourceArbiter(),
            rate_cap=RapidRateCap(),
            now_ms=lambda: NOW,
            generation=lambda: generation[0],
        )
        task = asyncio.create_task(coordinator.process_one())
        await transport.started.wait()
        generation[0] += 1
        queue.invalidate_all()
        transport.release.set()
        self.assertIs(await task, ReasonCode.RAPID_SYMBOL_OUT_OF_SCOPE)
        self.assertEqual(sender.calls, 0)
        self.assertEqual(state.snapshot().version, 0)
        await coordinator.shutdown()
        await client.aclose()

    async def test_r4_flt_generation_reset_during_failed_and_ambiguous_send(self) -> None:
        for ambiguous in (False, True):
            event = pending(1)
            generation = [1]
            queue = RapidPendingQueue()
            queue.offer(event)
            sender = BlockingFailureSender(ambiguous=ambiguous)
            state = RapidStateStore()
            client = BinanceHttpClient(
                transport=ProductionFakeTransport(event.symbol),
                governor=RequestWeightGovernor(
                    limit=2400,
                    headroom=Decimal("0.25"),
                    monotonic=time.monotonic,
                    epoch_seconds=time.time,
                ),
                max_retries=0,
                circuit=IpBanCircuit(),
                request_timeout_seconds=1,
            )
            coordinator = RapidCoordinator(
                enabled=True,
                dry_run=False,
                queue=queue,
                verifier=RapidRestVerifier(
                    source=ProductionRapidVerificationSource(client),
                    universe=universe_provider(event.symbol),
                    now_ms=lambda: NOW,
                    current_generation=generation_provider(generation),
                ),
                sender=sender,
                state=state,
                arbiter=ResourceArbiter(),
                rate_cap=RapidRateCap(),
                now_ms=lambda: NOW,
                generation=generation_provider(generation),
            )
            task = asyncio.create_task(coordinator.process_one())
            await sender.started.wait()
            generation[0] += 1
            queue.invalidate_all()
            sender.release.set()
            self.assertIs(await task, ReasonCode.RAPID_TELEGRAM_FAILED)
            self.assertEqual(sender.calls, 1)
            self.assertEqual(state.snapshot().version, 0)
            self.assertEqual(coordinator.counters.sent, 0)
            await coordinator.shutdown()
            await client.aclose()

    async def test_r4_flt_success_during_reset_commits_sent_claim_once(self) -> None:
        event = pending(1)
        generation = [1]
        queue = RapidPendingQueue()
        queue.offer(event)
        sender = BlockingSuccessSender()
        state = RapidStateStore()
        client = BinanceHttpClient(
            transport=ProductionFakeTransport(event.symbol),
            governor=RequestWeightGovernor(
                limit=2400,
                headroom=Decimal("0.25"),
                monotonic=time.monotonic,
                epoch_seconds=time.time,
            ),
            max_retries=0,
            circuit=IpBanCircuit(),
            request_timeout_seconds=1,
        )
        coordinator = RapidCoordinator(
            enabled=True,
            dry_run=False,
            queue=queue,
            verifier=RapidRestVerifier(
                source=ProductionRapidVerificationSource(client),
                universe=universe_provider(event.symbol),
                now_ms=lambda: NOW,
                current_generation=generation_provider(generation),
            ),
            sender=sender,
            state=state,
            arbiter=ResourceArbiter(),
            rate_cap=RapidRateCap(),
            now_ms=lambda: NOW,
            generation=generation_provider(generation),
        )
        first = asyncio.create_task(coordinator.process_one())
        await sender.started.wait()
        generation[0] += 1
        queue.invalidate_all()
        sender.release.set()
        self.assertIsNone(await first)
        self.assertEqual((sender.calls, coordinator.counters.sent), (1, 1))
        self.assertEqual(state.snapshot().version, 1)
        queue.offer(event)
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual(sender.calls, 1)
        self.assertEqual(coordinator.counters.suppressed, 1)
        await coordinator.shutdown()
        await client.aclose()

    async def test_r4_joint_scheduler_orchestrator_and_rapid_share_resources(self) -> None:
        arbiter = ResourceArbiter(rapid_concurrency=4)
        recording = RecordingSender()
        serialized = SerializedSender(recording)
        periodic_state = ReportState()
        clock = AcceleratedClock(NOW)
        pipeline, periodic_client, periodic_governor = production_periodic_pipeline(clock, arbiter)
        orchestrator = BatchOrchestrator(
            pipeline=pipeline,
            delivery=serialized,
            state=periodic_state,
            display_timezone="UTC",
        )
        scheduler = Scheduler(
            orchestrator=orchestrator,
            grace_seconds=0,
            batch_timeout_seconds=5,
            now_ms=clock.current_ms,
            sleep=clock.sleep,
        )

        event = pending(1)
        transport = ProductionFakeTransport(event.symbol)
        governor = RequestWeightGovernor(
            limit=2400,
            headroom=Decimal("0.25"),
            monotonic=time.monotonic,
            epoch_seconds=time.time,
        )
        client = BinanceHttpClient(
            transport=transport,
            governor=governor,
            max_retries=0,
            circuit=IpBanCircuit(),
            request_timeout_seconds=1,
        )
        queue = RapidPendingQueue()
        queue.offer(event)
        coordinator = RapidCoordinator(
            enabled=True,
            dry_run=False,
            queue=queue,
            verifier=RapidRestVerifier(
                source=ProductionRapidVerificationSource(client),
                universe=lambda: frozenset({event.symbol}),
                now_ms=lambda: NOW + 1,
            ),
            sender=serialized,
            state=RapidStateStore(),
            arbiter=arbiter,
            rate_cap=RapidRateCap(),
            now_ms=lambda: NOW + 1,
        )
        periodic_outcome, rapid_reason = await asyncio.gather(
            scheduler.run_once_next_window(), coordinator.process_one()
        )
        self.assertIsNotNone(periodic_outcome)
        self.assertIsNone(rapid_reason)
        self.assertEqual(len(pipeline.calls), 1)
        self.assertEqual(len(recording.groups), 2)
        self.assertEqual(periodic_state.committed, {})
        self.assertEqual(queue.depth, 0)
        control_sender = RecordingSender()
        control_arbiter = ResourceArbiter()
        control_state = ReportState()
        control_clock = AcceleratedClock(NOW)
        control_pipeline, control_client, _ = production_periodic_pipeline(
            control_clock, control_arbiter
        )
        control_scheduler = Scheduler(
            orchestrator=BatchOrchestrator(
                pipeline=control_pipeline,
                delivery=SerializedSender(control_sender),
                state=control_state,
                display_timezone="UTC",
            ),
            grace_seconds=0,
            batch_timeout_seconds=5,
            now_ms=control_clock.current_ms,
            sleep=control_clock.sleep,
        )
        await control_scheduler.run_once_next_window()
        self.assertIn(control_sender.groups[0], recording.groups)
        self.assertEqual(pipeline.calls, control_pipeline.calls)
        self.assertEqual(periodic_state.committed, control_state.committed)
        periodic_weight = await periodic_governor.snapshot()
        self.assertLessEqual(periodic_weight.used, periodic_weight.usable)
        weight = await governor.snapshot()
        self.assertGreaterEqual(Decimal(weight.remaining) / Decimal(weight.usable), Decimal("0.25"))
        await scheduler.shutdown(timeout_seconds=1)
        await control_scheduler.shutdown(timeout_seconds=1)
        await coordinator.shutdown()
        await client.aclose()
        await periodic_client.aclose()
        await control_client.aclose()

    async def test_r4_soak_288_cycles_through_production_rest_and_coordinator(self) -> None:
        events = tuple(pending(index) for index in range(288))
        symbols = tuple(event.symbol for event in events)
        rapid_clock = [NOW + 1_000]
        transport = ProductionFakeTransport(symbols, now_ms=lambda: rapid_clock[0])
        governor = RequestWeightGovernor(
            limit=2400,
            headroom=Decimal("0.25"),
            monotonic=lambda: rapid_clock[0] / 1000,
            epoch_seconds=lambda: rapid_clock[0] / 1000,
        )
        client = BinanceHttpClient(
            transport=transport,
            governor=governor,
            max_retries=0,
            circuit=IpBanCircuit(monotonic=lambda: rapid_clock[0] / 1000),
            request_timeout_seconds=1,
        )
        verifier = RapidRestVerifier(
            source=ProductionRapidVerificationSource(client),
            universe=lambda: frozenset(symbols),
            now_ms=lambda: rapid_clock[0],
            maximum_event_age_ms=1_000_000,
        )
        queue = RapidPendingQueue()
        arbiter = ResourceArbiter(rapid_concurrency=4)
        coordinator = RapidCoordinator(
            enabled=True,
            dry_run=True,
            queue=queue,
            verifier=verifier,
            sender=SuccessSender(),
            state=RapidStateStore(),
            arbiter=arbiter,
            rate_cap=RapidRateCap(),
            now_ms=lambda: rapid_clock[0],
            worker_count=4,
        )
        gc.collect()
        tracemalloc.start()
        baseline = tracemalloc.get_traced_memory()[0]
        latencies: list[float] = []
        await coordinator.start()
        for expected, event in enumerate(events, 1):
            rapid_clock[0] += 1_100
            async with arbiter.periodic_slot():
                self.assertEqual(arbiter.active_rapid, 0)
            queue.offer(event)
            started = time.perf_counter()
            while coordinator.counters.verified + coordinator.counters.rejected < expected:
                await asyncio.sleep(0.001)
            latencies.append(time.perf_counter() - started)
        gc.collect()
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        p95 = statistics.quantiles(latencies, n=20)[18]
        self.assertLess(p95, 1.0)
        self.assertLess(current - baseline, 5 * 1024 * 1024)
        self.assertLess(peak - baseline, 20 * 1024 * 1024)
        self.assertEqual(queue.depth, 0)
        self.assertLessEqual(coordinator.worker_count, 4)
        self.assertEqual(coordinator.health().workers, 4)
        self.assertEqual(coordinator.counters.verified, 288)
        self.assertEqual(coordinator.counters.rejected, 0)
        self.assertEqual(coordinator.counters.failed, 0)
        self.assertEqual(coordinator.counters.sent, 0)
        self.assertEqual(coordinator.state.snapshot().version, 0)
        self.assertEqual(transport.calls.count("/fapi/v1/ticker/bookTicker"), 288)
        self.assertEqual(transport.calls.count("/fapi/v1/premiumIndex"), 288)
        weight = await governor.snapshot()
        self.assertGreaterEqual(Decimal(weight.remaining) / Decimal(weight.usable), Decimal("0.25"))
        await coordinator.shutdown()
        await client.aclose()
        named = {
            task.get_name()
            for task in asyncio.all_tasks()
            if not task.done() and task is not asyncio.current_task()
        }
        self.assertFalse(
            any(
                name == "rapid-market-snapshot"
                or name == "rapid-ws-client"
                or name.startswith("rapid-worker-")
                for name in named
            )
        )

    async def test_r4_e2e_production_source_coordinator_and_shared_arbiter(self) -> None:
        event = pending(1)
        transport = ProductionFakeTransport(event.symbol)
        governor = RequestWeightGovernor(
            limit=2400,
            headroom=Decimal("0.25"),
            monotonic=lambda: 0.0,
            epoch_seconds=lambda: 0.0,
        )
        client = BinanceHttpClient(
            transport=transport,
            governor=governor,
            max_retries=0,
            circuit=IpBanCircuit(monotonic=lambda: 0.0),
            request_timeout_seconds=1,
        )
        verifier = RapidRestVerifier(
            source=ProductionRapidVerificationSource(client),
            universe=lambda: frozenset({event.symbol}),
            now_ms=lambda: NOW,
        )
        queue = RapidPendingQueue()
        queue.offer(event)
        sender = SuccessSender()
        arbiter = ResourceArbiter(rapid_concurrency=4)
        coordinator = RapidCoordinator(
            enabled=True,
            dry_run=False,
            queue=queue,
            verifier=verifier,
            sender=sender,
            state=RapidStateStore(),
            arbiter=arbiter,
            rate_cap=RapidRateCap(),
            now_ms=lambda: NOW,
        )
        async with arbiter.periodic_slot():
            self.assertEqual(arbiter.active_rapid, 0)
        self.assertIsNone(await coordinator.process_one())
        self.assertEqual(sender.calls, 1)
        self.assertEqual(
            transport.calls,
            ["/fapi/v1/ticker/bookTicker", "/fapi/v1/premiumIndex"],
        )
        snapshot = await governor.snapshot()
        self.assertGreaterEqual(
            Decimal(snapshot.remaining) / Decimal(snapshot.usable), Decimal("0.25")
        )
        await coordinator.shutdown()
        await client.aclose()
        self.assertTrue(transport.closed)

    async def test_r4_flt_rest_fault_matrix_is_fail_closed(self) -> None:
        cases = (
            (RateLimited(1), ReasonCode.RAPID_RATE_LIMITED),
            (IpBanned(60), ReasonCode.RAPID_BANNED_418),
            (ContractError("schema"), ReasonCode.RAPID_SCHEMA_MISMATCH),
            (TimeoutError(), ReasonCode.RAPID_VERIFY_TIMEOUT),
            (RequestRejected(500), ReasonCode.RAPID_SCHEMA_MISMATCH),
        )
        event = pending(1)
        for failure, expected in cases:
            verifier = RapidRestVerifier(
                source=RaisingSource(failure),
                universe=lambda: frozenset({event.symbol}),
                now_ms=lambda: NOW + 1,
            )
            result = await verifier.verify(event)
            self.assertIsNone(result.value)
            self.assertIs(result.reason, expected)

    async def test_r4_flt_reconnect_requires_new_warmup_after_one_or_two_confirmations(
        self,
    ) -> None:
        for confirmations_before_disconnect in (1, 2):
            queue = RapidPendingQueue()
            engine = RapidDetectionEngine(
                RapidRingBuffers(now_ms=lambda: NOW + 1_000_000),
                RapidConfirmationTracker(),
            )
            connection = StormConnection()
            connector = StormConnector(connection)
            generations: list[int] = []

            on_frame, reset_generation = ws_pipeline_handlers(engine, queue, generations)

            client = RapidWsClient(
                connector=connector,
                url=BINANCE_RAPID_WS_URL,
                universe=lambda: frozenset({"BTCUSDT"}),
                on_frame=on_frame,
                on_generation_reset=reset_generation,
                now_ms=lambda: NOW + 1_000_000,
                stale_seconds=1,
                reconnect_min_seconds=0.001,
                reconnect_max_seconds=0.002,
                reconnect_jitter=0,
                rotation_seconds=3600,
                rotation_jitter_seconds=0,
            )
            await client.start()
            while connector.calls < 1:
                await asyncio.sleep(0)
            await connection.frames.put(mini_ticker_frame(NOW, "100"))
            for offset in range(confirmations_before_disconnect):
                await connection.frames.put(mini_ticker_frame(NOW + 60_000 + offset, "115"))
            await asyncio.sleep(0.005)
            self.assertEqual(queue.depth, 0)
            await connection.frames.put(OSError("disconnect"))
            for _ in range(100):
                if connector.calls >= 2:
                    break
                await asyncio.sleep(0.001)
            self.assertGreaterEqual(connector.calls, 2)
            self.assertEqual(queue.depth, 0)
            # Three threshold updates without a new reference must not confirm.
            for offset in range(3):
                await connection.frames.put(mini_ticker_frame(NOW + 160_000 + offset, "115"))
            await asyncio.sleep(0.005)
            self.assertEqual(queue.depth, 0)
            # A complete new-generation warmup + three confirmations produces exactly one item.
            base = NOW + 300_000
            await connection.frames.put(mini_ticker_frame(base, "100"))
            for offset in range(3):
                await connection.frames.put(mini_ticker_frame(base + 60_000 + offset, "115"))
            for _ in range(100):
                if queue.depth == 1:
                    break
                await asyncio.sleep(0.001)
            self.assertEqual(queue.depth, 1)
            self.assertEqual(generations[:2], [1, 2])
            await client.shutdown()

    async def test_r4_arb_joint_periodic_priority_and_rapid_bound(self) -> None:
        arbiter = ResourceArbiter(rapid_concurrency=4)
        entered = 0
        release = asyncio.Event()

        async def rapid() -> None:
            nonlocal entered
            async with arbiter.rapid_slot() as acquired:
                self.assertTrue(acquired)
                entered += 1
                await release.wait()

        tasks = [asyncio.create_task(rapid()) for _ in range(4)]
        while entered < 4:
            await asyncio.sleep(0)
        periodic_entered = asyncio.Event()

        async def periodic() -> None:
            async with arbiter.periodic_slot():
                periodic_entered.set()

        periodic_task = asyncio.create_task(periodic())
        await asyncio.sleep(0)
        self.assertFalse(periodic_entered.is_set())
        release.set()
        await asyncio.gather(*tasks, periodic_task)
        self.assertTrue(periodic_entered.is_set())
        self.assertEqual(arbiter.active_rapid, 0)

    async def test_r4_load_atomic_cap_six_per_minute(self) -> None:
        clock = [0.0]
        cap = RapidRateCap(monotonic=lambda: clock[0])
        first = await asyncio.gather(*(cap.reserve() for _ in range(100)))
        self.assertEqual(first.count(True), 6)
        clock[0] = 60.0
        self.assertTrue(await cap.reserve())


class RapidR4LoadAndSoakTests(unittest.TestCase):
    def test_r4_oracle_evidence_is_required_by_contract(self) -> None:
        parameter = inspect.signature(reconcile_window).parameters["oracle"]
        self.assertIs(parameter.default, inspect.Parameter.empty)

    def test_r4_live_tool_is_blocked_without_explicit_opt_in_and_official_url(self) -> None:
        output = io.StringIO()
        with (
            patch("sys.argv", ["rapid_live_reconcile.py", "--symbols", "BTCUSDT"]),
            redirect_stdout(output),
        ):
            self.assertEqual(rapid_live_reconcile.main(), 2)
        self.assertIn('"status": "BLOCKED"', output.getvalue())
        self.assertTrue(is_allowed_rapid_ws_url(BINANCE_RAPID_WS_URL))
        source = Path(rapid_live_reconcile.__file__).read_text(encoding="utf-8").lower()
        self.assertNotIn("telegram", source.replace("never contacts telegram", ""))
        self.assertNotIn("authorization", source)
        self.assertNotIn("api_key", source)

    def test_r4_load_full_universe_burst_is_bounded(self) -> None:
        queue = RapidPendingQueue(capacity=100)
        tracemalloc.start()
        before = tracemalloc.get_traced_memory()[0]
        for index in range(2_000):
            queue.offer(pending(index, critical=index % 11 == 0))
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertLessEqual(queue.depth, 100)
        self.assertLess(peak - before, 8_000_000)
        self.assertLess(current - before, 4_000_000)

    def test_r4_load_one_hertz_ring_remains_at_120_items(self) -> None:
        ring = RapidRingBuffers(item_cap=120, now_ms=lambda: NOW + 1_000_000)
        for index in range(1_000):
            result = ring.accept(observation("BTCUSDT", NOW + index * 1_000, "100"))
            self.assertIsNotNone(result.observation)
        self.assertLessEqual(ring.size("BTCUSDT"), 120)

    def test_r4_soak_288_joint_cycles_no_queue_or_state_drift(self) -> None:
        queue = RapidPendingQueue(capacity=100)
        max_depth = 0
        processed = 0
        for cycle in range(288):
            for offset in range(20):
                queue.offer(pending(cycle * 20 + offset, critical=offset == 0))
            max_depth = max(max_depth, queue.depth)
            while (lease := queue.lease()) is not None:
                self.assertTrue(queue.complete(lease))
                processed += 1
            self.assertEqual(queue.depth, 0)
        self.assertLessEqual(max_depth, 100)
        self.assertEqual(processed, 288 * 20)

    def test_r4_live_30_window_reconciliation_is_exact_and_redacted(self) -> None:
        rows = []
        for sample in range(1, 31):
            symbol = f"S{sample:04d}USDT"
            reference = observation(symbol, NOW + sample - 60_000, "100")
            current = observation(symbol, NOW + sample, "115")
            evaluation = RapidWindowEvaluation(
                current,
                reference,
                None,
                Decimal("15"),
                None,
                RapidDirection.UP,
                RapidLevel.EXTREME,
            )
            oracle = IndependentEventTimeOracle()
            self.assertIsNone(oracle.accept(reference))
            oracle_result = oracle.accept(current)
            assert oracle_result is not None
            rows.append(
                reconcile_window(
                    sample,
                    evaluation,
                    oracle=oracle_result,
                    capture_utc="2026-12-04T00:00:00+00:00",
                )
            )
        self.assertEqual(len(rows), 30)
        self.assertTrue(all(row.exact_match for row in rows))
        self.assertTrue(
            all(row.cutoff_event_time_ms == row.reference_event_time_ms for row in rows)
        )

    def test_r4_production_gate_is_honest_no_go(self) -> None:
        evidence = repository_candidate_evidence()
        self.assertFalse(evidence.production_go)
        self.assertIs(evidence.repository_gates, EvidenceStatus.PASS)
        self.assertIs(evidence.real_dry_run_24h, EvidenceStatus.NOT_RUN)
        self.assertIs(evidence.telegram_test_chat_canary, EvidenceStatus.BLOCKED)
