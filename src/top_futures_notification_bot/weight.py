"""Request-weight accounting and shared rate-limit suspension."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal


class WeightBudgetExceeded(RuntimeError):
    """Raised before a call would consume the reserved request-weight headroom."""


@dataclass(frozen=True, slots=True)
class WeightSnapshot:
    limit: int
    used: int
    usable: int
    remaining: int


class RequestWeightGovernor:
    """Concurrency-safe IP request-weight governor for one Binance interval."""

    def __init__(
        self,
        *,
        limit: int,
        headroom: Decimal,
        monotonic: Callable[[], float],
        epoch_seconds: Callable[[], float] = time.time,
    ) -> None:
        if limit <= 0:
            raise ValueError("request-weight limit must be positive")
        if not Decimal("0") < headroom < Decimal("1"):
            raise ValueError("headroom must be in (0, 1)")
        self._limit = limit
        self._headroom = headroom
        self._usable = int(
            (Decimal(limit) * (Decimal("1") - headroom)).to_integral_value(rounding=ROUND_FLOOR)
        )
        self._used = 0
        self._epoch_seconds = epoch_seconds
        self._next_minute_boundary = (int(epoch_seconds()) // 60 + 1) * 60
        self._server_epoch_base: float | None = None
        self._server_monotonic_base: float | None = None
        self._suspended_until = 0.0
        self._monotonic = monotonic
        self._lock = asyncio.Lock()

    async def update_limit(self, limit: int) -> WeightSnapshot:
        """Atomically reconcile the exchange limit while preserving observed usage."""
        if limit <= 0:
            raise ValueError("request-weight limit must be positive")
        async with self._lock:
            self._reset_if_needed_unlocked()
            self._limit = limit
            self._usable = int(
                (Decimal(limit) * (Decimal("1") - self._headroom)).to_integral_value(
                    rounding=ROUND_FLOOR
                )
            )
            return self._snapshot_unlocked()

    async def reserve(self, weight: int) -> WeightSnapshot:
        if weight < 0:
            raise ValueError("request weight must not be negative")
        async with self._lock:
            self._reset_if_needed_unlocked()
            projected = self._used + weight
            if projected > self._usable:
                raise WeightBudgetExceeded(
                    f"projected request weight {projected} exceeds usable budget {self._usable}"
                )
            self._used = projected
            return self._snapshot_unlocked()

    async def observe_used_weight(self, value: str | None) -> WeightSnapshot:
        if value is None:
            return await self.snapshot()
        try:
            observed = int(value)
        except ValueError:
            return await self.snapshot()
        if observed < 0:
            return await self.snapshot()
        async with self._lock:
            self._reset_if_needed_unlocked()
            self._used = max(self._used, observed)
            return self._snapshot_unlocked()

    async def suspend(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("suspension must not be negative")
        async with self._lock:
            self._suspended_until = max(self._suspended_until, self._monotonic() + seconds)

    async def suspension_delay(self) -> float:
        async with self._lock:
            return max(0.0, self._suspended_until - self._monotonic())

    async def snapshot(self) -> WeightSnapshot:
        async with self._lock:
            self._reset_if_needed_unlocked()
            return self._snapshot_unlocked()

    async def synchronize_server_time(self, server_time_ms: int) -> None:
        """Anchor minute resets to Binance server time while advancing monotonically."""

        if not isinstance(server_time_ms, int) or server_time_ms <= 0:
            raise ValueError("server_time_ms must be a positive integer")
        async with self._lock:
            server_epoch = server_time_ms / 1000
            self._server_epoch_base = server_epoch
            self._server_monotonic_base = self._monotonic()
            self._next_minute_boundary = (int(server_epoch) // 60 + 1) * 60

    def _reset_if_needed_unlocked(self) -> None:
        if self._server_epoch_base is not None and self._server_monotonic_base is not None:
            now = self._server_epoch_base + (self._monotonic() - self._server_monotonic_base)
        else:
            now = self._epoch_seconds()
        if now >= self._next_minute_boundary:
            self._next_minute_boundary = (int(now) // 60 + 1) * 60
            self._used = 0

    def _snapshot_unlocked(self) -> WeightSnapshot:
        return WeightSnapshot(
            limit=self._limit,
            used=self._used,
            usable=self._usable,
            remaining=max(0, self._usable - self._used),
        )
