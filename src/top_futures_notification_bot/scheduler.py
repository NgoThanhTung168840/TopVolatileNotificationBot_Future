"""UTC five-minute scheduler with startup no-backfill and graceful stop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from .binance_http import BatchDeadline
from .orchestration import BatchOrchestrator, BatchOutcome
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
        orchestrator: BatchOrchestrator,
        grace_seconds: int,
        batch_timeout_seconds: float,
        now_ms: Callable[[], int],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._orchestrator, self._grace = orchestrator, grace_seconds
        self._timeout, self._now_ms, self._sleep = batch_timeout_seconds, now_ms, sleep
        self._stopping = False

    def stop(self) -> None:
        self._stopping = True

    async def run_once_next_window(self) -> BatchOutcome | None:
        as_of, trigger = next_trigger_ms(self._now_ms(), grace_seconds=self._grace)
        delay = max(0, trigger - self._now_ms()) / 1000
        await self._sleep(delay)
        if self._stopping:
            return None
        loop = asyncio.get_running_loop()
        return await self._orchestrator.run(
            as_of_ms=as_of, deadline=BatchDeadline.after(self._timeout, monotonic=loop.time)
        )

    async def serve(self) -> None:
        while not self._stopping:
            await self.run_once_next_window()
