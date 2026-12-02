"""UTC five-minute scheduler with startup no-backfill and graceful stop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .binance_http import BatchDeadline, BatchDeadlineExceeded
from .orchestration import BatchOutcome
from .time_window import FIVE_MINUTES_MS


def next_trigger_ms(now_ms: int, *, grace_seconds: int) -> tuple[int, int]:
    if now_ms < 0 or grace_seconds < 0:
        raise ValueError("time and grace must be non-negative")
    boundary = (now_ms // FIVE_MINUTES_MS + 1) * FIVE_MINUTES_MS
    return boundary, boundary + grace_seconds * 1000


class Scheduler:
    def __init__(
        self,
        *,
        orchestrator: OrchestratorPort,
        grace_seconds: int,
        batch_timeout_seconds: float,
        now_ms: Callable[[], int],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._orchestrator, self._grace = orchestrator, grace_seconds
        self._timeout, self._now_ms, self._sleep = batch_timeout_seconds, now_ms, sleep
        self._stopping = False
        self._stop_event = asyncio.Event()
        self._sleep_task: asyncio.Future[None] | None = None
        self._active: asyncio.Task[BatchOutcome] | None = None
        self._completed = 0
        self._failed = 0
        self._last_outcome: BatchOutcome | None = None
        self._status = ServiceStatus.READY

    def stop(self) -> None:
        self._stopping = True
        self._status = ServiceStatus.SHUTTING_DOWN
        self._stop_event.set()
        if self._sleep_task is not None and not self._sleep_task.done():
            self._sleep_task.cancel()

    def health_snapshot(self) -> SchedulerHealth:
        return SchedulerHealth(
            status=self._status,
            running=self._active is not None and not self._active.done(),
            completed=self._completed,
            failed=self._failed,
            last_outcome=self._last_outcome,
        )

    async def _wait_until_trigger(self, delay: float) -> bool:
        if self._stop_event.is_set():
            return False
        self._sleep_task = asyncio.ensure_future(self._sleep(delay))
        try:
            await self._sleep_task
            return not self._stop_event.is_set()
        except asyncio.CancelledError:
            if self._stopping:
                return False
            raise
        finally:
            self._sleep_task = None

    async def run_once_next_window(self) -> BatchOutcome | None:
        as_of, trigger = next_trigger_ms(self._now_ms(), grace_seconds=self._grace)
        delay = max(0, trigger - self._now_ms()) / 1000
        if not await self._wait_until_trigger(delay) or self._stopping:
            return None
        loop = asyncio.get_running_loop()
        self._active = asyncio.create_task(
            self._orchestrator.run(
                as_of_ms=as_of,
                deadline=BatchDeadline.after(self._timeout, monotonic=loop.time),
            )
        )
        try:
            outcome = await asyncio.wait_for(self._active, timeout=self._timeout)
        except BatchDeadlineExceeded:
            self._failed += 1
            self._last_outcome = BatchOutcome.FAILED_TECHNICAL
            self._status = ServiceStatus.DEGRADED
            return BatchOutcome.FAILED_TECHNICAL
        except TimeoutError:
            self._active.cancel()
            await asyncio.gather(self._active, return_exceptions=True)
            self._failed += 1
            self._last_outcome = BatchOutcome.FAILED_TECHNICAL
            self._status = ServiceStatus.DEGRADED
            return BatchOutcome.FAILED_TECHNICAL
        except asyncio.CancelledError:
            if self._stopping:
                raise
            self._failed += 1
            self._status = ServiceStatus.DEGRADED
            raise
        finally:
            self._active = None
        self._completed += 1
        if outcome in {BatchOutcome.FAILED_TECHNICAL, BatchOutcome.FAILED_TELEGRAM}:
            self._failed += 1
        self._last_outcome = outcome
        self._status = (
            ServiceStatus.DEGRADED
            if outcome in {BatchOutcome.FAILED_TECHNICAL, BatchOutcome.FAILED_TELEGRAM}
            else ServiceStatus.READY
        )
        return outcome

    async def serve(self) -> None:
        try:
            while not self._stopping:
                await self.run_once_next_window()
        finally:
            self._status = ServiceStatus.SHUTDOWN

    async def shutdown(self, *, timeout_seconds: float) -> None:
        if timeout_seconds <= 0:
            raise ValueError("shutdown timeout must be positive")
        self.stop()
        active = self._active
        if active is not None and not active.done():
            try:
                await asyncio.wait_for(asyncio.shield(active), timeout=timeout_seconds)
            except TimeoutError:
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
        self._status = ServiceStatus.SHUTDOWN


class OrchestratorPort(Protocol):
    async def run(self, *, as_of_ms: int, deadline: BatchDeadline) -> BatchOutcome: ...


class ServiceStatus(StrEnum):
    READY = "READY"
    DEGRADED = "DEGRADED"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    SHUTDOWN = "SHUTDOWN"


@dataclass(frozen=True, slots=True)
class SchedulerHealth:
    status: ServiceStatus
    running: bool
    completed: int
    failed: int
    last_outcome: BatchOutcome | None
