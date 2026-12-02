"""Async Binance public REST adapter with bounded retries and rate-limit policy."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .endpoints import ALLOWED_BINANCE_PATHS
from .weight import RequestWeightGovernor


class BinanceHttpError(RuntimeError):
    """Base error for public REST acquisition."""


class TransportFailure(BinanceHttpError):
    """Network transport failed after the configured retry budget."""


class ContractError(BinanceHttpError):
    """A successful HTTP response did not satisfy the JSON contract."""


class RequestRejected(BinanceHttpError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"Binance rejected public request with HTTP {status_code}")
        self.status_code = status_code


class RateLimited(BinanceHttpError):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"Binance rate limit exceeded; retry after {retry_after}s")
        self.retry_after = retry_after


class IpBanned(BinanceHttpError):
    def __init__(self, retry_after: float | None) -> None:
        super().__init__("Binance temporarily banned the client IP")
        self.retry_after = retry_after


class BatchDeadlineExceeded(BinanceHttpError):
    """The shared whole-batch monotonic deadline has expired."""


@dataclass(frozen=True, slots=True)
class BatchDeadline:
    expires_at: float
    monotonic: Callable[[], float]

    @classmethod
    def after(
        cls, seconds: float, *, monotonic: Callable[[], float] = time.monotonic
    ) -> BatchDeadline:
        if seconds <= 0:
            raise ValueError("batch timeout must be positive")
        return cls(expires_at=monotonic() + seconds, monotonic=monotonic)

    def remaining(self) -> float:
        remaining = self.expires_at - self.monotonic()
        if remaining <= 0:
            raise BatchDeadlineExceeded("whole-batch deadline expired")
        return remaining

    def ensure_delay_fits(self, delay: float) -> None:
        if delay >= self.remaining():
            raise BatchDeadlineExceeded("retry delay exceeds whole-batch deadline")


class IpBanCircuit:
    """Shared process-level circuit and cancellation signal for HTTP 418."""

    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._banned_until = 0.0
        self._generation = 0
        self._inflight: set[asyncio.Task[Any]] = set()
        self._lock = threading.Lock()
        self.cancel_requested = threading.Event()

    def trip(self, cooldown_seconds: float) -> None:
        current = asyncio.current_task()
        with self._lock:
            self._banned_until = max(self._banned_until, self._monotonic() + cooldown_seconds)
            self._generation += 1
            self.cancel_requested.set()
            to_cancel = tuple(task for task in self._inflight if task is not current)
        loop = asyncio.get_running_loop()
        for task in to_cancel:
            loop.call_soon(task.cancel)

    def register(self, task: asyncio.Task[Any]) -> None:
        with self._lock:
            self._inflight.add(task)

    def unregister(self, task: asyncio.Task[Any]) -> None:
        with self._lock:
            self._inflight.discard(task)

    def ensure_closed(self) -> int:
        with self._lock:
            if self._monotonic() < self._banned_until:
                raise IpBanned(self._banned_until - self._monotonic())
            if self.cancel_requested.is_set():
                self.cancel_requested.clear()
            return self._generation

    def ensure_generation(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation or self._monotonic() < self._banned_until:
                remaining = max(0.0, self._banned_until - self._monotonic())
                raise IpBanned(remaining)


_GLOBAL_IP_BAN_CIRCUIT = IpBanCircuit()


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status_code: int
    headers: Mapping[str, str]
    payload: Any = None
    json_error: Exception | None = None

    def json(self) -> Any:
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class AsyncTransport(Protocol):
    @property
    def request_timeout_seconds(self) -> float: ...

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse: ...

    async def aclose(self) -> None: ...


class HttpxTransport:
    """Production transport; policy remains in BinanceHttpClient."""

    def __init__(self, *, base_url: str, timeout_seconds: float, concurrency: int) -> None:
        if timeout_seconds <= 0 or concurrency <= 0:
            raise ValueError("timeout and concurrency must be positive")
        if base_url != "https://fapi.binance.com":
            raise ValueError("base_url must be the official Binance USD-M Futures origin")
        self._request_timeout_seconds = timeout_seconds
        limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds),
            limits=limits,
            follow_redirects=False,
            trust_env=False,
        )

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        try:
            response = await self._client.get(path, params=params)
        except httpx.TransportError as exc:
            raise TransportFailure("Binance transport failed") from exc
        try:
            payload = response.json()
            json_error: Exception | None = None
        except ValueError as exc:
            payload = None
            json_error = exc
        return HttpResponse(
            status_code=response.status_code,
            headers=response.headers,
            payload=payload,
            json_error=json_error,
        )

    @property
    def request_timeout_seconds(self) -> float:
        return self._request_timeout_seconds

    async def aclose(self) -> None:
        await self._client.aclose()


Sleep = Callable[[float], Awaitable[None]]


class BinanceHttpClient:
    """Read-only GET client for the approved Binance public market-data paths."""

    def __init__(
        self,
        *,
        transport: AsyncTransport,
        governor: RequestWeightGovernor,
        max_retries: int,
        sleep: Sleep = asyncio.sleep,
        jitter: Callable[[], float] = lambda: 0.0,
        circuit: IpBanCircuit | None = None,
        retry_after_fallback_seconds: float = 1.0,
        ip_ban_fallback_seconds: float = 60.0,
        request_timeout_seconds: float | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        if not 0 < retry_after_fallback_seconds <= 60:
            raise ValueError("429 fallback must be in (0, 60]")
        if not 0 < ip_ban_fallback_seconds <= 3600:
            raise ValueError("418 fallback must be in (0, 3600]")
        transport_timeout = transport.request_timeout_seconds
        if transport_timeout <= 0:
            raise ValueError("request timeout must be positive")
        if request_timeout_seconds is not None and request_timeout_seconds != transport_timeout:
            raise ValueError("client and transport request timeouts must match")
        self._transport = transport
        self._governor = governor
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter
        self._circuit = circuit or _GLOBAL_IP_BAN_CIRCUIT
        self._retry_after_fallback = retry_after_fallback_seconds
        self._ip_ban_fallback = ip_ban_fallback_seconds
        self._request_timeout = transport_timeout

    async def get_json(
        self,
        path: str,
        *,
        documented_weight: int,
        params: Mapping[str, str | int] | None = None,
        deadline: BatchDeadline | None = None,
    ) -> Any:
        if path not in ALLOWED_BINANCE_PATHS:
            raise ValueError("endpoint is not in the approved Binance allowlist")
        if not path.startswith("/") or "?" in path or "#" in path:
            raise ValueError("path must be an absolute query-free allowlisted path")

        last_transport_error: TransportFailure | None = None
        for attempt in range(self._max_retries + 1):
            self._circuit.ensure_closed()
            self._check_deadline(deadline)
            delay = await self._governor.suspension_delay()
            if delay > 0:
                self._check_delay(deadline, delay)
                await self._sleep(delay)
            generation = self._circuit.ensure_closed()
            self._check_deadline(deadline)
            if deadline is not None and deadline.remaining() < self._request_timeout:
                raise BatchDeadlineExceeded("remaining batch time is shorter than request timeout")
            await self._governor.reserve(documented_weight)
            task = asyncio.current_task()
            if task is None:  # pragma: no cover - coroutine execution always has a task.
                raise RuntimeError("HTTP request must run in an asyncio task")
            self._circuit.register(task)
            try:
                self._circuit.ensure_generation(generation)
                if deadline is None:
                    response = await self._transport.get(path, params=params)
                else:
                    try:
                        async with asyncio.timeout(deadline.remaining()):
                            response = await self._transport.get(path, params=params)
                    except TimeoutError as exc:
                        raise BatchDeadlineExceeded(
                            "transport exceeded whole-batch deadline"
                        ) from exc
            except asyncio.CancelledError:
                self._circuit.ensure_generation(generation)
                raise
            except TransportFailure as exc:
                last_transport_error = exc
                if attempt == self._max_retries:
                    raise
                await self._sleep_checked(deadline, self._backoff(attempt))
                continue
            finally:
                self._circuit.unregister(task)

            self._check_deadline(deadline)
            await self._governor.observe_used_weight(
                _header(response.headers, "X-MBX-USED-WEIGHT-1M")
            )
            status = response.status_code
            if status == 418:
                retry_after = _retry_after(response.headers) or self._ip_ban_fallback
                self._circuit.trip(retry_after)
                raise IpBanned(retry_after)
            self._circuit.ensure_generation(generation)
            if 200 <= status < 300:
                try:
                    return response.json()
                except (TypeError, ValueError) as exc:
                    raise ContractError("Binance returned malformed JSON") from exc
            if status == 429:
                retry_after = _retry_after(response.headers) or self._retry_after_fallback
                await self._governor.suspend(retry_after)
                if attempt == self._max_retries:
                    raise RateLimited(retry_after)
                continue
            if status == 408 or 500 <= status < 600:
                if attempt == self._max_retries:
                    raise RequestRejected(status)
                await self._sleep_checked(deadline, self._backoff(attempt))
                continue
            raise RequestRejected(status)

        if last_transport_error is not None:  # pragma: no cover - loop is exhaustive.
            raise last_transport_error
        raise AssertionError("unreachable retry state")  # pragma: no cover

    async def aclose(self) -> None:
        await self._transport.aclose()

    def _backoff(self, attempt: int) -> float:
        jitter = float(self._jitter())
        return float(0.5 * (2**attempt) + max(0.0, min(jitter, 0.25)))

    @staticmethod
    def _check_deadline(deadline: BatchDeadline | None) -> None:
        if deadline is not None:
            deadline.remaining()

    @staticmethod
    def _check_delay(deadline: BatchDeadline | None, delay: float) -> None:
        if deadline is not None:
            deadline.ensure_delay_fits(delay)

    async def _sleep_checked(self, deadline: BatchDeadline | None, delay: float) -> None:
        self._check_delay(deadline, delay)
        await self._sleep(delay)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _retry_after(headers: Mapping[str, str]) -> float | None:
    value = _header(headers, "Retry-After")
    if value is None:
        return None
    try:
        parsed = float(value)
    except ValueError:
        return None
    if parsed < 0:
        return None
    return float(parsed)
