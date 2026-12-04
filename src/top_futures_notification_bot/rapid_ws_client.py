"""Bounded, cancellation-safe WebSocket lifecycle for Rapid Move ingestion."""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Protocol, runtime_checkable

from websockets.asyncio.client import connect as WebSocketConnect

from .domain import ReasonCode
from .endpoints import is_allowed_rapid_ws_url
from .rapid_event_parser import RapidFrameError, RapidFrameResult, parse_rapid_frame


@runtime_checkable
class RapidConnection(Protocol):
    async def recv(self) -> str | bytes: ...
    async def ping(self) -> Awaitable[float]: ...
    async def close(self) -> None: ...


class RapidConnector(Protocol):
    async def connect(self, url: str) -> RapidConnection: ...


class _NoRedirectConnect(WebSocketConnect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


class WebsocketsConnector:
    """Production adapter with environment proxies and unbounded queues disabled."""

    async def connect(self, url: str) -> RapidConnection:
        if not is_allowed_rapid_ws_url(url):
            raise ValueError("rapid WebSocket URL is not allowlisted")
        connection = await _NoRedirectConnect(
            url,
            proxy=None,
            max_size=1_048_576,
            max_queue=16,
            open_timeout=10,
            close_timeout=5,
            ping_interval=None,
            compression=None,
        )
        if (
            connection.request is None
            or str(connection.request.path) != "/market/ws/!miniTicker@arr"
        ):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(connection.close(), timeout=5)
            raise RuntimeError("redirected WebSocket path rejected")
        return connection


@dataclass(slots=True)
class RapidWsCounters:
    connections: int = 0
    reconnects: int = 0
    valid_events: int = 0
    invalid_records: int = 0
    invalid_frames: int = 0
    pongs: int = 0
    stale_disconnects: int = 0
    rotations: int = 0
    invalid_storms: int = 0
    remote_disconnects: int = 0


@dataclass(frozen=True, slots=True)
class RapidWsHealth:
    enabled: bool
    running: bool
    ready: bool
    degraded: bool
    generation: int
    reason: ReasonCode | None
    counters: RapidWsCounters


class SessionEnd(StrEnum):
    STOPPED = "STOPPED"
    ROTATED = "ROTATED"
    STALE = "STALE"
    REMOTE_ERROR = "REMOTE_ERROR"
    INVALID_STORM = "INVALID_STORM"


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    end: SessionEnd
    duration_seconds: float

    @property
    def planned_rotation(self) -> bool:
        return self.end is SessionEnd.ROTATED


class RapidWsClient:
    def __init__(
        self,
        *,
        connector: RapidConnector,
        url: str,
        universe: Callable[[], frozenset[str]],
        on_frame: Callable[[RapidFrameResult], Awaitable[None]],
        on_generation_reset: Callable[[int], None],
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        monotonic: Callable[[], float] = time.monotonic,
        stale_seconds: float = 10,
        reconnect_min_seconds: float = 1,
        reconnect_max_seconds: float = 30,
        reconnect_jitter: float = 0.2,
        rotation_seconds: float = 82_200,
        rotation_jitter_seconds: float = 300,
        future_tolerance_ms: int = 5_000,
        invalid_storm_threshold: int = 20,
        invalid_storm_window_seconds: float = 10,
        healthy_reset_seconds: float = 60,
        close_timeout_seconds: float = 5,
        random_value: Callable[[], float] = random.random,
        on_backoff: Callable[[float], None] = lambda _delay: None,
    ) -> None:
        if not is_allowed_rapid_ws_url(url):
            raise ValueError("rapid WebSocket URL is not allowlisted")
        self._connector, self._url, self._universe = connector, url, universe
        self._on_frame, self._on_generation_reset = on_frame, on_generation_reset
        self._now_ms, self._monotonic = now_ms, monotonic
        self._stale, self._backoff_min, self._backoff_max = (
            stale_seconds,
            reconnect_min_seconds,
            reconnect_max_seconds,
        )
        self._jitter, self._rotation, self._rotation_jitter = (
            reconnect_jitter,
            rotation_seconds,
            rotation_jitter_seconds,
        )
        self._future_tolerance_ms, self._random = future_tolerance_ms, random_value
        self._storm_threshold = invalid_storm_threshold
        self._storm_window = invalid_storm_window_seconds
        self._healthy_reset = healthy_reset_seconds
        self._close_timeout = close_timeout_seconds
        self._on_backoff = on_backoff
        self._stop = asyncio.Event()
        self._active: RapidConnection | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._ready = False
        self._degraded = False
        self._generation = 0
        self._health_reason: ReasonCode | None = None
        self.counters = RapidWsCounters()

    def health_snapshot(self) -> RapidWsHealth:
        return RapidWsHealth(
            True,
            self._running,
            self._ready,
            self._degraded,
            self._generation,
            self._health_reason,
            replace(self.counters),
        )

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="rapid-ws-client")

    async def run(self) -> None:
        self._running = True
        delay = self._backoff_min
        try:
            while not self._stop.is_set():
                try:
                    connection = await self._connector.connect(self._url)
                    self._active = connection
                    self.counters.connections += 1
                    self._generation += 1
                    self._on_generation_reset(self._generation)
                    self._ready, self._degraded, self._health_reason = True, False, None
                    outcome = await self._session(connection)
                    self._apply_outcome(outcome)
                    if outcome.planned_rotation or outcome.duration_seconds >= self._healthy_reset:
                        delay = self._backoff_min
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._ready, self._degraded = False, True
                finally:
                    await self._close_active()
                if self._stop.is_set():
                    break
                self.counters.reconnects += 1
                jitter = 1 + self._jitter * ((self._random() * 2) - 1)
                actual_delay = max(0, delay * jitter)
                self._on_backoff(actual_delay)
                await self._wait_or_stop(actual_delay)
                delay = min(self._backoff_max, delay * 2)
        finally:
            self._ready = False
            self._running = False
            await self._close_active()

    async def _session(self, connection: RapidConnection) -> SessionOutcome:
        started = self._monotonic()
        rotation_at = started + self._rotation - self._rotation_jitter * self._random()
        invalid_times: deque[float] = deque()
        try:
            while not self._stop.is_set():
                remaining_rotation = rotation_at - self._monotonic()
                if remaining_rotation <= 0:
                    self.counters.rotations += 1
                    return self._session_outcome(SessionEnd.ROTATED, started)
                try:
                    frame = await asyncio.wait_for(
                        connection.recv(), timeout=min(self._stale, remaining_rotation)
                    )
                except TimeoutError:
                    if self._monotonic() >= rotation_at:
                        self.counters.rotations += 1
                        return self._session_outcome(SessionEnd.ROTATED, started)
                    try:
                        pong_waiter = await connection.ping()
                        await asyncio.wait_for(pong_waiter, timeout=self._stale)
                        self.counters.pongs += 1
                        continue
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        self.counters.stale_disconnects += 1
                        return self._session_outcome(SessionEnd.STALE, started)
                try:
                    result = parse_rapid_frame(
                        frame,
                        universe=self._universe(),
                        received_monotonic=self._monotonic(),
                        now_ms=self._now_ms(),
                        future_tolerance_ms=self._future_tolerance_ms,
                    )
                except RapidFrameError:
                    self.counters.invalid_frames += 1
                    invalid_times.append(self._monotonic())
                    if self._storm_detected(invalid_times):
                        return self._session_outcome(SessionEnd.INVALID_STORM, started)
                    continue
                self.counters.valid_events += len(result.accepted)
                self.counters.invalid_records += len(result.rejected)
                storm_rejections = sum(
                    rejection.reason
                    in {
                        ReasonCode.RAPID_INVALID_RECORD,
                        ReasonCode.RAPID_INVALID_PRICE,
                        ReasonCode.RAPID_INVALID_EVENT_TIME,
                    }
                    for rejection in result.rejected
                )
                invalid_times.extend([self._monotonic()] * storm_rejections)
                await self._on_frame(result)
                if self._storm_detected(invalid_times):
                    return self._session_outcome(SessionEnd.INVALID_STORM, started)
        except asyncio.CancelledError:
            raise
        except Exception:
            return self._session_outcome(SessionEnd.REMOTE_ERROR, started)
        return self._session_outcome(SessionEnd.STOPPED, started)

    def _session_outcome(self, end: SessionEnd, started: float) -> SessionOutcome:
        return SessionOutcome(end, max(0, self._monotonic() - started))

    def _apply_outcome(self, outcome: SessionOutcome) -> None:
        self._ready = False
        if outcome.end is SessionEnd.STALE:
            self._degraded = True
            self._health_reason = ReasonCode.RAPID_WS_STALE
        elif outcome.end is SessionEnd.REMOTE_ERROR:
            self.counters.remote_disconnects += 1
            self._degraded = True
            self._health_reason = ReasonCode.RAPID_WS_REMOTE_ERROR
        elif outcome.end is SessionEnd.INVALID_STORM:
            self._degraded = True
            self._health_reason = ReasonCode.RAPID_INVALID_STORM
        else:
            self._degraded = False
            self._health_reason = None

    def _storm_detected(self, invalid_times: deque[float]) -> bool:
        cutoff = self._monotonic() - self._storm_window
        while invalid_times and invalid_times[0] < cutoff:
            invalid_times.popleft()
        if len(invalid_times) < self._storm_threshold:
            return False
        self.counters.invalid_storms += 1
        self._ready, self._degraded = False, True
        self._health_reason = ReasonCode.RAPID_INVALID_STORM
        return True

    async def _wait_or_stop(self, delay: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=delay)

    async def _close_active(self) -> None:
        connection, self._active = self._active, None
        if connection is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(connection.close(), timeout=self._close_timeout)

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        self._stop.set()
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        if self._task is not None:
            task = self._task
            task.cancel()
            remaining = max(0, deadline - asyncio.get_running_loop().time())
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(task, timeout=remaining)
            if task.done():
                self._task = None
        else:
            remaining = max(0, deadline - asyncio.get_running_loop().time())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._close_active(), timeout=remaining)


class RapidWsSubsystem:
    """Feature gate that guarantees disabled mode creates no task or connection."""

    def __init__(self, enabled: bool, client: RapidWsClient) -> None:
        self.enabled, self.client = enabled, client

    def health_snapshot(self) -> RapidWsHealth:
        if self.enabled:
            return self.client.health_snapshot()
        return RapidWsHealth(False, False, False, False, 0, None, RapidWsCounters())

    async def start(self) -> None:
        if self.enabled:
            await self.client.start()

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        if self.enabled:
            await self.client.shutdown(timeout_seconds)
