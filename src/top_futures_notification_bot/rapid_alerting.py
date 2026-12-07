"""Neutral Rapid rendering, global rate cap, arbitration and transactional delivery."""

from __future__ import annotations

import asyncio
import contextlib
import html
import inspect
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from .binance_http import BatchDeadline
from .domain import ReasonCode
from .rapid_detection import RapidPendingEvent
from .rapid_queue import RapidPendingQueue
from .rapid_state import RapidStateAction, RapidStateStore, project_alert
from .rapid_verifier import RapidRestVerifier, RapidVerification
from .renderer import split_html_blocks
from .telegram import DeliveryResult


def _decimal(value: Decimal, places: int = 4, *, sign: bool = False) -> str:
    rendered = f"{value:.{places}f}"
    return f"+{rendered}" if sign and value > 0 else rendered


def render_rapid_alert(verification: RapidVerification, *, now_ms: int) -> tuple[str, ...]:
    event, book, premium = verification.event, verification.book, verification.premium
    symbol = html.escape(event.symbol, quote=True)
    event_utc = datetime.fromtimestamp(event.current.event_time_ms / 1000, tz=UTC)
    ict = event_utc.astimezone(ZoneInfo("Asia/Bangkok"))
    age_seconds = max(0, now_ms - event.current.event_time_ms) // 1000
    return_30 = "N/A" if event.return_30s is None else _decimal(event.return_30s, sign=True) + "%"
    block = (
        f"<b>[RAPID] Rapid Move Alert · {symbol}</b>\n"
        f"Direction: {event.direction.value} | Level: {event.level.value}\n"
        f"Return 60s: {_decimal(event.return_60s, sign=True)}% | Return 30s: {return_30}\n"
        f"Last: {_decimal(event.current.price, 8)} | Mark: {_decimal(premium.mark_price, 8)}\n"
        f"Spread: {_decimal(book.spread_bps)} bps | "
        f"Top book: {_decimal(book.top_book_notional, 2)} USDT\n"
        f"Event: {ict.strftime('%Y-%m-%d %H:%M:%S ICT')} / "
        f"{event_utc.strftime('%H:%M:%S UTC')} | Data age: {age_seconds}s\n"
        f'<a href="https://www.binance.com/en/futures/{symbol}">Binance Futures</a>\n'
        "Quan sát dữ liệu, không phải khuyến nghị giao dịch."
    )
    forbidden = ("LONG", "SHORT", "BUY", "SELL")
    if any(word in block.upper() for word in forbidden):
        raise ValueError("rapid alert contains forbidden trading wording")
    return split_html_blocks((block,))


class RapidRateCap:
    def __init__(
        self,
        *,
        limit: int = 6,
        window_seconds: float = 60,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit <= 0 or window_seconds <= 0:
            raise ValueError("Rapid Telegram rate policy must be positive")
        self.limit, self.window_seconds, self._monotonic = limit, window_seconds, monotonic
        self._sent: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def reserve(self) -> bool:
        """Atomically consume one slot before send; ambiguous sends keep the slot."""
        async with self._lock:
            now = self._monotonic()
            while self._sent and self._sent[0] <= now - self.window_seconds:
                self._sent.popleft()
            if len(self._sent) >= self.limit:
                return False
            self._sent.append(now)
            return True


class ResourceArbiter:
    """Periodic work has absolute priority over at most four Rapid leases."""

    def __init__(
        self,
        *,
        rapid_concurrency: int = 4,
        rapid_budget_allowed: Callable[[], bool | Awaitable[bool]] = lambda: True,
    ) -> None:
        if rapid_concurrency <= 0:
            raise ValueError("Rapid concurrency must be positive")
        self._periodic = False
        self._active_rapid = 0
        self._limit = rapid_concurrency
        self._budget_allowed = rapid_budget_allowed
        self._condition = asyncio.Condition()

    async def set_periodic(self, active: bool) -> None:
        async with self._condition:
            self._periodic = active
            self._condition.notify_all()

    @asynccontextmanager
    async def periodic_slot(self) -> AsyncIterator[None]:
        """Stop new Rapid work, drain active leases, then grant exclusive periodic use."""
        async with self._condition:
            self._periodic = True
            while self._active_rapid:
                await self._condition.wait()
        try:
            yield
        finally:
            async with self._condition:
                self._periodic = False
                self._condition.notify_all()

    @asynccontextmanager
    async def rapid_slot(self) -> AsyncIterator[bool]:
        async with self._condition:
            while self._periodic or self._active_rapid >= self._limit:
                await self._condition.wait()
            budget = self._budget_allowed()
            allowed = await budget if inspect.isawaitable(budget) else budget
            if not allowed:
                yield False
                return
            self._active_rapid += 1
        try:
            yield True
        finally:
            async with self._condition:
                self._active_rapid -= 1
                self._condition.notify_all()

    @asynccontextmanager
    async def background_slot(self) -> AsyncIterator[bool]:
        """Generic alias used by non-periodic subsystems such as trend verification."""
        async with self.rapid_slot() as allowed:
            yield allowed

    @property
    def active_rapid(self) -> int:
        return self._active_rapid

    @property
    def active_background(self) -> int:
        return self._active_rapid


class RapidSender(Protocol):
    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult: ...


class SerializedSender:
    """One shared message-group lock prevents periodic/rapid multipart interleaving."""

    def __init__(self, sender: RapidSender) -> None:
        self._sender = sender
        self._lock = asyncio.Lock()

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        async with self._lock:
            deadline.remaining()
            return await self._sender.send(parts, deadline=deadline)


class RapidAdminPort(Protocol):
    async def notify(self, code: ReasonCode, detail: str) -> None: ...

    async def recovered(self, previous: ReasonCode) -> None: ...


@dataclass(slots=True)
class RapidCoordinatorCounters:
    verified: int = 0
    rejected: int = 0
    sent: int = 0
    failed: int = 0
    suppressed: int = 0
    rate_limited: int = 0
    stale_projection: int = 0
    arbiter_pauses: int = 0


@dataclass(frozen=True, slots=True)
class RapidCoordinatorHealth:
    running: bool
    ready: bool
    degraded: bool
    reason: ReasonCode | None
    workers: int


class RapidCoordinator:
    def __init__(
        self,
        *,
        enabled: bool,
        dry_run: bool,
        queue: RapidPendingQueue,
        verifier: RapidRestVerifier,
        sender: RapidSender,
        state: RapidStateStore,
        arbiter: ResourceArbiter,
        rate_cap: RapidRateCap,
        now_ms: Callable[[], int],
        monotonic: Callable[[], float] = time.monotonic,
        generation: Callable[[], int] = lambda: 0,
        admin: RapidAdminPort | None = None,
        cooldown_ms: int = 300_000,
        worker_count: int = 4,
        event_deadline_seconds: float = 8,
    ) -> None:
        if worker_count <= 0 or event_deadline_seconds <= 0:
            raise ValueError("Rapid worker/deadline policy must be positive")
        self.enabled, self.dry_run = enabled, dry_run
        self.queue, self.verifier, self.sender = queue, verifier, sender
        self.state, self.arbiter, self.rate_cap = state, arbiter, rate_cap
        self.now_ms, self.monotonic = now_ms, monotonic
        self.generation, self.admin, self.cooldown_ms = generation, admin, cooldown_ms
        self.worker_count = worker_count
        self.event_deadline_seconds = event_deadline_seconds
        self.counters = RapidCoordinatorCounters()
        self._workers: tuple[asyncio.Task[None], ...] = ()
        self._stop = asyncio.Event()
        self._last_reason: ReasonCode | None = None

    async def process_one(self) -> ReasonCode | None:
        if not self.enabled:
            return None
        lease = self.queue.lease()
        if lease is None:
            return None
        complete_lease = True
        try:
            deadline = BatchDeadline(
                self.monotonic() + self.event_deadline_seconds,
                monotonic=self.monotonic,
            )
            generation = self.generation()
            async with self.arbiter.rapid_slot() as acquired:
                if not acquired:
                    self.counters.arbiter_pauses += 1
                    complete_lease = False
                    self.queue.release(lease)
                    return ReasonCode.RAPID_RATE_LIMITED
                verified = await self.verifier.verify(
                    lease.event, generation=generation, deadline=deadline
                )
            if verified.value is None:
                self.counters.rejected += 1
                self._last_reason = verified.reason
                await self._notify(verified.reason)
                return verified.reason
            if not self.queue.is_current(lease) or generation != self.generation():
                self.counters.stale_projection += 1
                return ReasonCode.RAPID_STALE_PROJECTION
            self.counters.verified += 1
            snapshot = self.state.snapshot()
            sent_time_ms = self.now_ms()
            projection = project_alert(
                snapshot.states,
                lease.event,
                sent_time_ms=sent_time_ms,
                cooldown_ms=self.cooldown_ms,
                base_version=snapshot.version,
            )
            if projection.action is RapidStateAction.SUPPRESS:
                self.counters.suppressed += 1
                return None
            if self.dry_run:
                return None
            if not self.queue.is_current(lease) or generation != self.generation():
                self.counters.stale_projection += 1
                return ReasonCode.RAPID_STALE_PROJECTION
            if not await self.rate_cap.reserve():
                self.counters.rate_limited += 1
                return ReasonCode.RAPID_GLOBAL_RATE_CAP
            deadline.remaining()
            parts = render_rapid_alert(verified.value, now_ms=self.now_ms())
            delivery = await self.sender.send(parts, deadline=deadline)
            if not delivery.success:
                self.counters.failed += 1
                self._last_reason = ReasonCode.RAPID_TELEGRAM_FAILED
                await self._notify(ReasonCode.RAPID_TELEGRAM_FAILED)
                return ReasonCode.RAPID_TELEGRAM_FAILED
            if not self.state.commit(projection) and not self._reconcile_sent(
                lease.event, sent_time_ms
            ):
                self.counters.stale_projection += 1
                return ReasonCode.RAPID_STALE_PROJECTION
            self.counters.sent += 1
            if self._last_reason is not None and self.admin is not None:
                with contextlib.suppress(Exception):
                    await self.admin.recovered(self._last_reason)
            self._last_reason = None
            return None
        except Exception:
            self.counters.failed += 1
            self._last_reason = ReasonCode.RAPID_SCHEMA_MISMATCH
            await self._notify(ReasonCode.RAPID_SCHEMA_MISMATCH)
            return ReasonCode.RAPID_SCHEMA_MISMATCH
        finally:
            if complete_lease:
                self.queue.complete(lease)

    async def start(self) -> None:
        if self.enabled and not self._workers:
            self._stop.clear()
            self._workers = tuple(
                asyncio.create_task(self._worker(), name=f"rapid-worker-{index}")
                for index in range(self.worker_count)
            )

    async def _worker(self) -> None:
        while not self._stop.is_set():
            if self.queue.depth == 0:
                await asyncio.sleep(0.01)
            else:
                await self.process_one()

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        self._stop.set()
        self.verifier.cancel_inflight()
        loop = asyncio.get_running_loop()
        expires_at = loop.time() + timeout_seconds
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*self._workers, return_exceptions=True),
                    max(0, expires_at - loop.time()),
                )
        self._workers = tuple(worker for worker in self._workers if not worker.done())
        remaining = max(0, expires_at - loop.time())
        if remaining:
            await self.verifier.shutdown(remaining)

    def health(self) -> RapidCoordinatorHealth:
        running = bool(self._workers) and not self._stop.is_set()
        return RapidCoordinatorHealth(
            running=running,
            ready=running and self._last_reason is None,
            degraded=running and self._last_reason is not None,
            reason=self._last_reason,
            workers=sum(not worker.done() for worker in self._workers),
        )

    def _reconcile_sent(self, event: RapidPendingEvent, sent_time_ms: int) -> bool:
        """Record confirmed external reality after a concurrent CAS winner."""
        for _ in range(3):
            snapshot = self.state.snapshot()
            projection = project_alert(
                snapshot.states,
                event,
                sent_time_ms=sent_time_ms,
                cooldown_ms=self.cooldown_ms,
                base_version=snapshot.version,
            )
            if projection.action is RapidStateAction.SUPPRESS:
                return True
            if self.state.commit(projection):
                return True
        return False

    async def _notify(self, reason: ReasonCode | None) -> None:
        if self.admin is None or reason is None:
            return
        with contextlib.suppress(Exception):
            await self.admin.notify(reason, "rapid pipeline rejected an event")
