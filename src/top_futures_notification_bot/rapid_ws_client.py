"""Bounded, cancellation-safe WebSocket lifecycle for Rapid Move ingestion."""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from websockets.asyncio.client import connect as WebSocketConnect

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
            await connection.close()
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


@dataclass(frozen=True, slots=True)
class RapidWsHealth:
    enabled: bool
    running: bool
    ready: bool
    degraded: bool
    generation: int
    counters: RapidWsCounters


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
        random_value: Callable[[], float] = random.random,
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
        self._stop = asyncio.Event()
        self._active: RapidConnection | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._ready = False
        self._degraded = False
        self._generation = 0
        self.counters = RapidWsCounters()

    def health_snapshot(self) -> RapidWsHealth:
        return RapidWsHealth(
            True,
            self._running,
            self._ready,
            self._degraded,
            self._generation,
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
                    self._ready, self._degraded = True, False
                    await self._session(connection)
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
                await self._wait_or_stop(max(0, delay * jitter))
                delay = min(self._backoff_max, delay * 2)
        finally:
            self._ready = False
            self._running = False
            await self._close_active()

    async def _session(self, connection: RapidConnection) -> None:
        started = self._monotonic()
        rotation_at = started + self._rotation - self._rotation_jitter * self._random()
        while not self._stop.is_set():
            remaining_rotation = rotation_at - self._monotonic()
            if remaining_rotation <= 0:
                self.counters.rotations += 1
                return
            try:
                frame = await asyncio.wait_for(
                    connection.recv(), timeout=min(self._stale, remaining_rotation)
                )
            except TimeoutError:
                if self._monotonic() >= rotation_at:
                    self.counters.rotations += 1
                    return
                try:
                    pong_waiter = await connection.ping()
                    await asyncio.wait_for(pong_waiter, timeout=self._stale)
                    self.counters.pongs += 1
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.counters.stale_disconnects += 1
                    return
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
                continue
            self.counters.valid_events += len(result.accepted)
            self.counters.invalid_records += len(result.rejected)
            await self._on_frame(result)

    async def _wait_or_stop(self, delay: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=delay)

    async def _close_active(self) -> None:
        connection, self._active = self._active, None
        if connection is not None:
            with contextlib.suppress(Exception):
                await connection.close()

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        self._stop.set()
        await self._close_active()
        if self._task is not None:
            task, self._task = self._task, None
            task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True), timeout=timeout_seconds
                )
            except TimeoutError:
                await asyncio.gather(task, return_exceptions=True)


class RapidWsSubsystem:
    """Feature gate that guarantees disabled mode creates no task or connection."""

    def __init__(self, enabled: bool, client: RapidWsClient) -> None:
        self.enabled, self.client = enabled, client

    def health_snapshot(self) -> RapidWsHealth:
        if self.enabled:
            return self.client.health_snapshot()
        return RapidWsHealth(False, False, False, False, 0, RapidWsCounters())

    async def start(self) -> None:
        if self.enabled:
            await self.client.start()

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        if self.enabled:
            await self.client.shutdown(timeout_seconds)
