"""Async Binance public REST adapter with bounded retries and rate-limit policy."""

from __future__ import annotations

import asyncio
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
    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse: ...

    async def aclose(self) -> None: ...


class HttpxTransport:
    """Production transport; policy remains in BinanceHttpClient."""

    def __init__(self, *, base_url: str, timeout_seconds: float, concurrency: int) -> None:
        if timeout_seconds <= 0 or concurrency <= 0:
            raise ValueError("timeout and concurrency must be positive")
        limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds),
            limits=limits,
            follow_redirects=False,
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
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        self._transport = transport
        self._governor = governor
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter

    async def get_json(
        self,
        path: str,
        *,
        documented_weight: int,
        params: Mapping[str, str | int] | None = None,
    ) -> Any:
        if path not in ALLOWED_BINANCE_PATHS:
            raise ValueError("endpoint is not in the approved Binance allowlist")

        last_transport_error: TransportFailure | None = None
        for attempt in range(self._max_retries + 1):
            delay = await self._governor.suspension_delay()
            if delay > 0:
                await self._sleep(delay)
            await self._governor.reserve(documented_weight)
            try:
                response = await self._transport.get(path, params=params)
            except TransportFailure as exc:
                last_transport_error = exc
                if attempt == self._max_retries:
                    raise
                await self._sleep(self._backoff(attempt))
                continue

            await self._governor.observe_used_weight(
                _header(response.headers, "X-MBX-USED-WEIGHT-1M")
            )
            status = response.status_code
            if 200 <= status < 300:
                try:
                    return response.json()
                except (TypeError, ValueError) as exc:
                    raise ContractError("Binance returned malformed JSON") from exc
            if status == 418:
                raise IpBanned(_retry_after(response.headers))
            if status == 429:
                retry_after = _retry_after(response.headers) or 0.0
                await self._governor.suspend(retry_after)
                if attempt == self._max_retries:
                    raise RateLimited(retry_after)
                continue
            if status == 408 or 500 <= status < 600:
                if attempt == self._max_retries:
                    raise RequestRejected(status)
                await self._sleep(self._backoff(attempt))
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
