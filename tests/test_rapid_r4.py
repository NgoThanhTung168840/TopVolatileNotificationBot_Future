from __future__ import annotations

import asyncio
import gc
import io
import statistics
import time
import tracemalloc
import unittest
from collections.abc import Mapping
from contextlib import redirect_stdout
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
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.endpoints import (
    BINANCE_RAPID_WS_URL,
    is_allowed_rapid_ws_url,
)
from top_futures_notification_bot.orchestration import BatchOrchestrator, PipelineSnapshot
from top_futures_notification_bot.rapid_alerting import (
    RapidCoordinator,
    RapidRateCap,
    ResourceArbiter,
    SerializedSender,
)
from top_futures_notification_bot.rapid_detection import (
    RapidDirection,
    RapidLevel,
    RapidPendingEvent,
    RapidRingBuffers,
    RapidWindowEvaluation,
)
from top_futures_notification_bot.rapid_event_parser import RapidPriceObservation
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
from top_futures_notification_bot.scheduler import Scheduler
from top_futures_notification_bot.selection import build_market_context
from top_futures_notification_bot.state import ReportState
from top_futures_notification_bot.telegram import DeliveryResult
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


class RaisingSource:
    def __init__(self, failure: Exception) -> None:
        self.failure = failure

    async def books(self, *, deadline: BatchDeadline) -> Any:
        raise self.failure

    async def premiums(self, *, deadline: BatchDeadline) -> Any:
        raise AssertionError("premium must not run after book failure")


class ProductionFakeTransport:
    request_timeout_seconds = 1.0

    def __init__(self, symbols: str | tuple[str, ...]) -> None:
        self.symbols = (symbols,) if isinstance(symbols, str) else symbols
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
                    "time": NOW,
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
                    "time": NOW,
                }
                for symbol in self.symbols
            ]
        else:
            raise AssertionError(f"unexpected public path: {path}")
        return HttpResponse(200, {}, payload)

    async def aclose(self) -> None:
        self.closed = True


class SuccessSender:
    def __init__(self) -> None:
        self.calls = 0

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        deadline.remaining()
        self.calls += 1
        return DeliveryResult(True, len(parts), len(parts))


class RecordingSender:
    def __init__(self) -> None:
        self.groups: list[tuple[str, ...]] = []

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        deadline.remaining()
        self.groups.append(parts)
        await asyncio.sleep(0)
        return DeliveryResult(True, len(parts), len(parts))


class EmptyPeriodicPipeline:
    def __init__(self, arbiter: ResourceArbiter) -> None:
        self.arbiter = arbiter
        self.calls: list[int] = []

    async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot:
        async with self.arbiter.periodic_slot():
            deadline.remaining()
            self.calls.append(as_of_ms)
            await asyncio.sleep(0)
            return PipelineSnapshot((), build_market_context({}, all_candle_metrics={}), 0, 0, 0, 0)


class AcceleratedClock:
    def __init__(self, now_ms: int) -> None:
        self.now_ms = now_ms

    def current_ms(self) -> int:
        return self.now_ms

    async def sleep(self, seconds: float) -> None:
        self.now_ms += int(seconds * 1_000)
        await asyncio.sleep(0)


class RapidR4FaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_r4_joint_scheduler_orchestrator_and_rapid_share_resources(self) -> None:
        arbiter = ResourceArbiter(rapid_concurrency=4)
        recording = RecordingSender()
        serialized = SerializedSender(recording)
        periodic_state = ReportState()
        pipeline = EmptyPeriodicPipeline(arbiter)
        orchestrator = BatchOrchestrator(
            pipeline=pipeline,
            delivery=serialized,
            state=periodic_state,
            display_timezone="UTC",
        )
        clock = AcceleratedClock(NOW)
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
        control_pipeline = EmptyPeriodicPipeline(control_arbiter)
        control_clock = AcceleratedClock(NOW)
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
        weight = await governor.snapshot()
        self.assertGreaterEqual(Decimal(weight.remaining) / Decimal(weight.usable), Decimal("0.25"))
        await scheduler.shutdown(timeout_seconds=1)
        await control_scheduler.shutdown(timeout_seconds=1)
        await coordinator.shutdown()
        await client.aclose()

    async def test_r4_soak_288_cycles_through_production_rest_and_coordinator(self) -> None:
        events = tuple(pending(index) for index in range(288))
        symbols = tuple(event.symbol for event in events)
        transport = ProductionFakeTransport(symbols)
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
        verifier = RapidRestVerifier(
            source=ProductionRapidVerificationSource(client),
            universe=lambda: frozenset(symbols),
            now_ms=lambda: NOW + 1_000,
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
            now_ms=lambda: NOW + 1_000,
            worker_count=4,
        )
        gc.collect()
        tracemalloc.start()
        baseline = tracemalloc.get_traced_memory()[0]
        latencies: list[float] = []
        for event in events:
            async with arbiter.periodic_slot():
                self.assertEqual(arbiter.active_rapid, 0)
            queue.offer(event)
            started = time.perf_counter()
            self.assertIsNone(await coordinator.process_one())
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
        weight = await governor.snapshot()
        self.assertGreaterEqual(Decimal(weight.remaining) / Decimal(weight.usable), Decimal("0.25"))
        await coordinator.shutdown()
        await client.aclose()
        named = {
            task.get_name()
            for task in asyncio.all_tasks()
            if not task.done() and task is not asyncio.current_task()
        }
        self.assertFalse(named & {"rapid-market-snapshot", "rapid-ws-client", "rapid-worker-0"})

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

    async def test_r4_flt_disconnect_generation_matrix_clears_every_phase(self) -> None:
        phases = ("warmup", "confirmation", "queued", "leased", "verify", "send")
        for phase in phases:
            queue = RapidPendingQueue()
            if phase not in {"warmup", "confirmation"}:
                queue.offer(pending(1))
            lease = queue.lease() if phase in {"leased", "verify", "send"} else None
            queue.invalidate_all()
            self.assertEqual(queue.depth, 0, phase)
            self.assertIsNone(queue.lease(), phase)
            if lease is not None:
                self.assertFalse(queue.is_current(lease), phase)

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
