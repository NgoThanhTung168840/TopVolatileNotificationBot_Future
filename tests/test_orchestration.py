from __future__ import annotations

import asyncio
import unittest
from dataclasses import replace

from top_futures_notification_bot.binance_http import BatchDeadline
from top_futures_notification_bot.orchestration import (
    BatchOrchestrator,
    BatchOutcome,
    PipelineSnapshot,
)
from top_futures_notification_bot.scoring import score_enriched_candidates
from top_futures_notification_bot.selection import MarketBreadth, MarketContext
from top_futures_notification_bot.state import ReportState
from top_futures_notification_bot.telegram import DeliveryResult

from .test_scoring import enriched

AS_OF = 1_796_259_900_000


def snapshot(*, attempted: int = 10, successful: int = 10, universe: int = 500) -> PipelineSnapshot:
    return PipelineSnapshot(
        (),
        MarketContext(MarketBreadth(0, 0, 0, None, 0), None, None),
        universe,
        0,
        attempted,
        successful,
    )


class Pipeline:
    def __init__(self, result: PipelineSnapshot | BaseException, gate: asyncio.Event | None = None):
        self.result, self.gate, self.calls = result, gate, 0

    async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot:
        self.calls += 1
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class Delivery:
    def __init__(self, success: bool = True):
        self.success, self.calls = success, 0

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        self.calls += 1
        return DeliveryResult(
            self.success, len(parts) if self.success else 0, len(parts), None if self.success else 1
        )


class Admin:
    def __init__(self) -> None:
        self.alerts: list[tuple[str, str, int]] = []

    async def alert(self, *, code: str, detail: str, partial_parts: int = 0) -> None:
        self.alerts.append((code, detail, partial_parts))


class OrchestrationTests(unittest.IsolatedAsyncioTestCase):
    def make(
        self, pipeline: Pipeline, delivery: Delivery | None, *, dry: bool = False
    ) -> tuple[BatchOrchestrator, ReportState]:
        state = ReportState()
        return BatchOrchestrator(
            pipeline=pipeline, delivery=delivery, state=state, display_timezone="UTC", dry_run=dry
        ), state

    async def test_empty_heartbeat_duplicate_and_telegram_failure_state(self) -> None:
        delivery = Delivery()
        app, state = self.make(Pipeline(snapshot()), delivery)
        deadline = BatchDeadline.after(10)
        self.assertEqual(
            await app.run(as_of_ms=AS_OF, deadline=deadline), BatchOutcome.SUCCESS_HEARTBEAT
        )
        self.assertEqual(dict(state.committed), {})
        self.assertEqual(delivery.calls, 0)
        self.assertEqual(
            await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
            BatchOutcome.SKIPPED_DUPLICATE_AS_OF,
        )
        candidates = tuple(score_enriched_candidates({"NEW": enriched("NEW")}).values())
        failed, state2 = self.make(
            Pipeline(replace(snapshot(), candidates=candidates)), Delivery(False)
        )
        state2.commit(state2.project(("OLD",)))
        self.assertEqual(
            await failed.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
            BatchOutcome.FAILED_TELEGRAM,
        )
        self.assertIn("OLD", state2.committed)
        self.assertEqual(
            await failed.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
            BatchOutcome.FAILED_TELEGRAM,
        )

    async def test_dependency_and_coverage_failures_are_technical(self) -> None:
        for result in (RuntimeError("exchange"), snapshot(attempted=100, successful=89)):
            app, _ = self.make(Pipeline(result), Delivery())
            self.assertEqual(
                await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
                BatchOutcome.FAILED_TECHNICAL,
            )

    async def test_empty_universe_is_valid_heartbeat(self) -> None:
        app, _ = self.make(Pipeline(snapshot(attempted=0, successful=0, universe=0)), Delivery())
        self.assertEqual(
            await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
            BatchOutcome.SUCCESS_HEARTBEAT,
        )

    async def test_admin_failure_then_single_recovery(self) -> None:
        class SequencePipeline(Pipeline):
            async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot:
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("core failed")
                return snapshot()

        admin = Admin()
        app = BatchOrchestrator(
            pipeline=SequencePipeline(snapshot()),
            delivery=Delivery(),
            admin=admin,
            state=ReportState(),
            display_timezone="UTC",
        )
        self.assertEqual(
            await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
            BatchOutcome.FAILED_TECHNICAL,
        )
        self.assertEqual(
            await app.run(as_of_ms=AS_OF + 300_000, deadline=BatchDeadline.after(10)),
            BatchOutcome.SUCCESS_HEARTBEAT,
        )
        self.assertEqual(
            await app.run(as_of_ms=AS_OF + 600_000, deadline=BatchDeadline.after(10)),
            BatchOutcome.SUCCESS_HEARTBEAT,
        )
        self.assertEqual([alert[0] for alert in admin.alerts], ["BATCH_TECHNICAL", "RECOVERY"])

    async def test_hard_deadline_cancels_pipeline_and_alerts_without_commit(self) -> None:
        cancelled = asyncio.Event()

        class SlowPipeline:
            async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot:
                try:
                    await asyncio.Event().wait()
                    raise AssertionError("unreachable")
                finally:
                    cancelled.set()

        admin = Admin()
        state = ReportState()
        state.commit(state.project(("OLD",)))
        app = BatchOrchestrator(
            pipeline=SlowPipeline(),
            delivery=Delivery(),
            admin=admin,
            state=state,
            display_timezone="UTC",
        )
        outcome = await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(0.01))
        self.assertEqual(outcome, BatchOutcome.FAILED_TECHNICAL)
        self.assertTrue(cancelled.is_set())
        self.assertIn("OLD", state.committed)
        self.assertEqual(admin.alerts[0][0], "BATCH_DEADLINE")
        pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        self.assertEqual(pending, [])

    async def test_no_overlap(self) -> None:
        gate = asyncio.Event()
        app, _ = self.make(Pipeline(snapshot(), gate), Delivery())
        first = asyncio.create_task(app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)))
        await asyncio.sleep(0)
        self.assertEqual(
            await app.run(as_of_ms=AS_OF + 300_000, deadline=BatchDeadline.after(10)),
            BatchOutcome.SKIPPED_OVERLAP,
        )
        gate.set()
        self.assertEqual(await first, BatchOutcome.SUCCESS_HEARTBEAT)

    async def test_dry_run_never_sends_or_commits(self) -> None:
        app, state = self.make(Pipeline(snapshot()), None, dry=True)
        self.assertEqual(
            await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)), BatchOutcome.DRY_RUN
        )
        self.assertEqual(dict(state.committed), {})
        self.assertEqual(
            await app.run(as_of_ms=AS_OF, deadline=BatchDeadline.after(10)),
            BatchOutcome.SKIPPED_DUPLICATE_AS_OF,
        )
