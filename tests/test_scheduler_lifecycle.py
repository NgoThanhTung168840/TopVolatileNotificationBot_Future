from __future__ import annotations

import asyncio
import unittest

from top_futures_notification_bot.binance_http import BatchDeadline
from top_futures_notification_bot.orchestration import BatchOutcome
from top_futures_notification_bot.scheduler import Scheduler, ServiceStatus


class FakeClock:
    def __init__(self, now_ms: int = 1_800_000_000_000) -> None:
        self.now = now_ms

    def __call__(self) -> int:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += int(seconds * 1000)
        await asyncio.sleep(0)


class FakeOrchestrator:
    def __init__(self, outcomes: list[BatchOutcome] | None = None) -> None:
        self.outcomes = outcomes or [BatchOutcome.SUCCESS_HEARTBEAT]
        self.as_of: list[int] = []
        self.active = 0
        self.maximum_active = 0
        self.gate: asyncio.Event | None = None
        self.cancelled = False

    async def run(self, *, as_of_ms: int, deadline: BatchDeadline) -> BatchOutcome:
        deadline.remaining()
        self.as_of.append(as_of_ms)
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        try:
            if self.gate is not None:
                await self.gate.wait()
            index = len(self.as_of) - 1
            return self.outcomes[index % len(self.outcomes)]
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        finally:
            self.active -= 1


class SchedulerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_wakes_pending_sleep_and_health_shutdown(self) -> None:
        orchestrator = FakeOrchestrator()
        scheduler = Scheduler(
            orchestrator=orchestrator,
            grace_seconds=10,
            batch_timeout_seconds=5,
            now_ms=lambda: 1_800_000_000_001,
        )
        service = asyncio.create_task(scheduler.serve())
        await asyncio.sleep(0)
        scheduler.stop()
        await asyncio.wait_for(service, timeout=1)
        health = scheduler.health_snapshot()
        self.assertEqual(health.status, ServiceStatus.SHUTDOWN)
        self.assertFalse(health.running)
        self.assertEqual(orchestrator.as_of, [])

    async def test_shutdown_bounded_wait_then_cancels_active(self) -> None:
        clock = FakeClock()
        orchestrator = FakeOrchestrator()
        orchestrator.gate = asyncio.Event()
        scheduler = Scheduler(
            orchestrator=orchestrator,
            grace_seconds=0,
            batch_timeout_seconds=60,
            now_ms=clock,
            sleep=clock.sleep,
        )
        running = asyncio.create_task(scheduler.run_once_next_window())
        while not orchestrator.as_of:
            await asyncio.sleep(0)
        await scheduler.shutdown(timeout_seconds=0.01)
        with self.assertRaises(asyncio.CancelledError):
            await running
        self.assertTrue(orchestrator.cancelled)
        self.assertEqual(scheduler.health_snapshot().status, ServiceStatus.SHUTDOWN)
        self.assertEqual(asyncio.all_tasks(), {asyncio.current_task()})

    async def test_deadline_failure_degrades_then_next_cycle_recovers(self) -> None:
        class DeadlineThenSuccess(FakeOrchestrator):
            async def run(self, *, as_of_ms: int, deadline: BatchDeadline) -> BatchOutcome:
                self.as_of.append(as_of_ms)
                if len(self.as_of) == 1:
                    raise TimeoutError
                return BatchOutcome.SUCCESS_HEARTBEAT

        clock = FakeClock()
        orchestrator = DeadlineThenSuccess()
        scheduler = Scheduler(
            orchestrator=orchestrator,
            grace_seconds=0,
            batch_timeout_seconds=5,
            now_ms=clock,
            sleep=clock.sleep,
        )
        self.assertEqual(await scheduler.run_once_next_window(), BatchOutcome.FAILED_TECHNICAL)
        self.assertEqual(scheduler.health_snapshot().status, ServiceStatus.DEGRADED)
        self.assertEqual(await scheduler.run_once_next_window(), BatchOutcome.SUCCESS_HEARTBEAT)
        self.assertEqual(scheduler.health_snapshot().status, ServiceStatus.READY)

    async def test_actual_scheduler_accelerated_24h_fault_soak(self) -> None:
        clock = FakeClock()
        outcomes = [
            BatchOutcome.SUCCESS_HEARTBEAT,
            BatchOutcome.FAILED_TECHNICAL,
            BatchOutcome.FAILED_TELEGRAM,
            BatchOutcome.SUCCESS_REPORTED,
        ]
        orchestrator = FakeOrchestrator(outcomes)
        scheduler = Scheduler(
            orchestrator=orchestrator,
            grace_seconds=10,
            batch_timeout_seconds=5,
            now_ms=clock,
            sleep=clock.sleep,
        )
        baseline_tasks = len(asyncio.all_tasks())
        observed = []
        for _ in range(288):
            observed.append(await scheduler.run_once_next_window())
        self.assertEqual(len(orchestrator.as_of), 288)
        self.assertEqual(len(set(orchestrator.as_of)), 288)
        self.assertEqual(orchestrator.maximum_active, 1)
        self.assertEqual(len(asyncio.all_tasks()), baseline_tasks)
        self.assertEqual(observed.count(BatchOutcome.FAILED_TECHNICAL), 72)
        health = scheduler.health_snapshot()
        self.assertEqual(health.completed, 288)
        self.assertEqual(health.failed, 144)
