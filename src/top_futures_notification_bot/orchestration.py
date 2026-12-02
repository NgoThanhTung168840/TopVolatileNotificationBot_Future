"""Batch state machine that owns terminal outcome and atomic report state."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

from .binance_http import BatchDeadline, BatchDeadlineExceeded
from .renderer import Report, render_heartbeat, render_report
from .scoring import ScoredCandidate
from .selection import MarketContext
from .state import ReportState
from .telegram import DeliveryResult


class BatchOutcome(StrEnum):
    SUCCESS_REPORTED = "SUCCESS_REPORTED"
    SUCCESS_HEARTBEAT = "SUCCESS_HEARTBEAT"
    FAILED_TECHNICAL = "FAILED_TECHNICAL"
    FAILED_TELEGRAM = "FAILED_TELEGRAM"
    SKIPPED_OVERLAP = "SKIPPED_OVERLAP"
    SKIPPED_DUPLICATE_AS_OF = "SKIPPED_DUPLICATE_AS_OF"
    SKIPPED_STALE_AS_OF = "SKIPPED_STALE_AS_OF"
    DRY_RUN = "DRY_RUN"


@dataclass(frozen=True, slots=True)
class PipelineSnapshot:
    candidates: tuple[ScoredCandidate, ...]
    context: MarketContext
    universe_count: int
    eligible_count: int
    kline_attempted: int
    kline_successful: int


class PipelinePort(Protocol):
    """Adapter executes core→klines/book→selection→premium/OI→score/context."""

    async def build(self, *, as_of_ms: int, deadline: BatchDeadline) -> PipelineSnapshot: ...


class DeliveryPort(Protocol):
    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult: ...


class AdminPort(Protocol):
    async def alert(self, *, code: str, detail: str, partial_parts: int = 0) -> None: ...


@dataclass(slots=True)
class HealthCounters:
    started: int = 0
    reported: int = 0
    heartbeat: int = 0
    technical_failed: int = 0
    telegram_failed: int = 0
    overlap_skipped: int = 0
    duplicate_skipped: int = 0
    stale_skipped: int = 0


class BatchOrchestrator:
    def __init__(
        self,
        *,
        pipeline: PipelinePort,
        delivery: DeliveryPort | None,
        admin: AdminPort | None = None,
        state: ReportState,
        display_timezone: str,
        minimum_kline_coverage: float = 0.90,
        dry_run: bool = False,
        logger: logging.Logger | None = None,
    ) -> None:
        if not 0 < minimum_kline_coverage <= 1:
            raise ValueError("minimum kline coverage must be in (0, 1]")
        self._pipeline, self._delivery, self._state = pipeline, delivery, state
        self._admin = admin
        self._timezone = ZoneInfo(display_timezone)
        self._coverage = minimum_kline_coverage
        self._dry_run = dry_run
        self._logger = logger or logging.getLogger("top_futures_notification_bot")
        self._lock = asyncio.Lock()
        self._last_successful_as_of: int | None = None
        self._last_dry_run_as_of: int | None = None
        self._degraded = False
        self.health = HealthCounters()

    async def run(self, *, as_of_ms: int, deadline: BatchDeadline) -> BatchOutcome:
        if self._lock.locked():
            self.health.overlap_skipped += 1
            return BatchOutcome.SKIPPED_OVERLAP
        async with self._lock:
            if as_of_ms in {self._last_successful_as_of, self._last_dry_run_as_of}:
                self.health.duplicate_skipped += 1
                return BatchOutcome.SKIPPED_DUPLICATE_AS_OF
            if self._last_successful_as_of is not None and as_of_ms < self._last_successful_as_of:
                self.health.stale_skipped += 1
                return BatchOutcome.SKIPPED_STALE_AS_OF
            self.health.started += 1
            self._logger.info("batch_started as_of_ms=%s", as_of_ms)
            try:
                async with asyncio.timeout(deadline.remaining()):
                    return await self._execute(as_of_ms=as_of_ms, deadline=deadline)
            except asyncio.CancelledError:
                raise
            except (TimeoutError, BatchDeadlineExceeded) as exc:
                self.health.technical_failed += 1
                self._degraded = True
                await self._alert("BATCH_DEADLINE", type(exc).__name__)
                return BatchOutcome.FAILED_TECHNICAL
            except Exception as exc:
                self.health.technical_failed += 1
                self._degraded = True
                self._logger.error(
                    "batch_failed as_of_ms=%s error=%s", as_of_ms, type(exc).__name__
                )
                await self._alert("BATCH_TECHNICAL", type(exc).__name__)
                return BatchOutcome.FAILED_TECHNICAL

    async def _execute(self, *, as_of_ms: int, deadline: BatchDeadline) -> BatchOutcome:
        snapshot = await self._pipeline.build(as_of_ms=as_of_ms, deadline=deadline)
        if snapshot.universe_count > 0 and snapshot.kline_attempted <= 0:
            raise RuntimeError("invalid kline coverage denominator")
        if snapshot.kline_attempted > 0 and (
            snapshot.kline_successful / snapshot.kline_attempted < self._coverage
        ):
            raise RuntimeError("kline coverage below policy")
        if len(snapshot.candidates) > 3:
            raise RuntimeError("pipeline returned more than Top 3")
        symbols = tuple(candidate.symbol for candidate in snapshot.candidates)
        projection = self._state.project(symbols)
        as_of = datetime.fromtimestamp(as_of_ms / 1000, tz=self._timezone)
        if snapshot.candidates:
            parts = render_report(
                Report(
                    as_of,
                    snapshot.universe_count,
                    snapshot.eligible_count,
                    snapshot.candidates,
                    projection.ranks,
                    snapshot.context,
                )
            )
            success_outcome = BatchOutcome.SUCCESS_REPORTED
        else:
            parts = render_heartbeat(
                as_of=as_of,
                universe_count=snapshot.universe_count,
                eligible_count=snapshot.eligible_count,
            )
            success_outcome = BatchOutcome.SUCCESS_HEARTBEAT
        if self._dry_run:
            self._last_dry_run_as_of = as_of_ms
            return BatchOutcome.DRY_RUN
        elif self._delivery is None:
            raise RuntimeError("delivery is required outside dry-run")
        else:
            delivery = await self._delivery.send(parts, deadline=deadline)
        deadline.remaining()
        if not delivery.success:
            self.health.telegram_failed += 1
            self._degraded = True
            await self._alert(
                "TELEGRAM_PARTIAL",
                delivery.error_code or "delivery failed",
                partial_parts=delivery.sent_parts,
            )
            return BatchOutcome.FAILED_TELEGRAM
        self._state.commit(projection)
        self._last_successful_as_of = as_of_ms
        if self._degraded:
            await self._alert("RECOVERY", "batch processing healthy")
            self._degraded = False
        if success_outcome is BatchOutcome.SUCCESS_REPORTED:
            self.health.reported += 1
        else:
            self.health.heartbeat += 1
        return success_outcome

    async def _alert(self, code: str, detail: str, *, partial_parts: int = 0) -> None:
        if self._admin is None:
            return
        try:
            await self._admin.alert(code=code, detail=detail, partial_parts=partial_parts)
        except Exception as exc:
            self._logger.error("admin_alert_failed error=%s", type(exc).__name__)
