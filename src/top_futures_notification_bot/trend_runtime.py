"""T4 runtime integration for closed 1m trend observations.

The runtime is deliberately dependency-injected: the frozen T2 evaluator is the
only component allowed to turn a causal 75-candle slice into a candidate.  This
keeps production fail-closed while T2 is NO_GO, yet makes ingestion, lifecycle,
verification, delivery and resource isolation executable and testable.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Protocol

from .binance_http import BatchDeadline
from .rapid_alerting import RapidRateCap, ResourceArbiter
from .telegram import DeliveryResult
from .trend_alerting import commit_trend_delivery, render_trend_alert
from .trend_features import TrendCandle, TrendFeatureReason
from .trend_queue import TrendCandidate, TrendPendingQueue
from .trend_state import (
    TrendEvidence,
    TrendLifecyclePolicy,
    TrendPhase,
    TrendStateStore,
    advance_lifecycle,
)
from .trend_verifier import TrendRestVerifier


class TrendRuntimeReason(StrEnum):
    INVALID_FRAME = "TREND_INVALID_FRAME"
    OPEN_CANDLE = "TREND_OPEN_CANDLE"
    OUTSIDE_UNIVERSE = "TREND_OUTSIDE_UNIVERSE"
    WARMING_UP = "TREND_WARMING_UP"
    GENERATION_CHANGED = "TREND_GENERATION_CHANGED"
    RESOURCE_DEFERRED = "TREND_RESOURCE_DEFERRED"
    RATE_CAPPED = "TREND_RATE_CAPPED"


@dataclass(frozen=True, slots=True)
class TrendRuntimeCounters:
    closed_candles: int = 0
    invalid_frames: int = 0
    warmups: int = 0
    candidates: int = 0
    verified: int = 0
    delivered: int = 0
    rejected: int = 0
    generation_resets: int = 0


@dataclass(frozen=True, slots=True)
class TrendRuntimeHealth:
    enabled: bool
    running: bool
    generation: int
    queue_depth: int
    counters: TrendRuntimeCounters


@dataclass(frozen=True, slots=True)
class TrendEvaluation:
    candidate: TrendCandidate
    evidence: TrendEvidence


class TrendEvaluator(Protocol):
    def __call__(
        self, candles: tuple[TrendCandle, ...], generation: int
    ) -> TrendEvaluation | None: ...


class TrendSender(Protocol):
    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult: ...


class TrendClosedCandleBuffer:
    """Bounded, generation-aware warm-up store; no business data is persisted."""

    def __init__(self, *, capacity: int = 75) -> None:
        if capacity != 75:
            raise ValueError("trend warm-up must contain exactly 75 candles")
        self._capacity = capacity
        self._generation = 0
        self._items: dict[str, deque[TrendCandle]] = {}

    @property
    def generation(self) -> int:
        return self._generation

    def reset_generation(self, generation: int) -> None:
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            raise ValueError("generation must be a non-negative integer")
        self._generation = generation
        self._items.clear()

    def ingest(
        self, candle: TrendCandle, *, universe: frozenset[str]
    ) -> tuple[TrendCandle, ...] | None:
        if candle.symbol not in universe:
            return None
        if not candle.is_closed:
            raise ValueError(TrendFeatureReason.OPEN_OR_FUTURE_CANDLE)
        items = self._items.setdefault(candle.symbol, deque(maxlen=self._capacity))
        if items and candle.open_time_ms <= items[-1].open_time_ms:
            if candle.open_time_ms == items[-1].open_time_ms:
                return None
            raise ValueError(TrendFeatureReason.CANDLE_GAP)
        if items and candle.open_time_ms != items[-1].open_time_ms + 60_000:
            items.clear()
        items.append(candle)
        return tuple(items) if len(items) == self._capacity else None


def parse_closed_kline_frame(payload: str | bytes | dict[str, Any]) -> TrendCandle | None:
    """Parse Binance USD-M `@kline_1m`; open candles are ignored."""
    try:
        raw = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
        event_time = _strict_int(raw["E"])
        symbol = raw["s"]
        kline = raw["k"]
        if kline["i"] != "1m":
            raise ValueError("only 1m klines are accepted")
        if kline["x"] is not True:
            return None
        open_time, close_time = _strict_int(kline["t"]), _strict_int(kline["T"])
        if close_time != open_time + 59_999:
            raise ValueError("invalid kline identity")
        numbers = tuple(Decimal(str(kline[key])) for key in ("o", "h", "l", "c", "q"))
        if any(not value.is_finite() for value in numbers):
            raise ValueError("non-finite kline")
        trades = _strict_int(kline["n"])
        if not isinstance(symbol, str) or not symbol.isupper() or trades < 0:
            raise ValueError("invalid kline fields")
        return TrendCandle(
            symbol=symbol,
            open_time_ms=open_time,
            close_time_ms=close_time,
            open=numbers[0],
            high=numbers[1],
            low=numbers[2],
            close=numbers[3],
            quote_volume=numbers[4],
            trade_count=trades,
            is_closed=True,
            source_event_time_ms=event_time,
        )
    except (KeyError, TypeError, InvalidOperation, json.JSONDecodeError) as exc:
        raise ValueError(TrendRuntimeReason.INVALID_FRAME) from exc


def _strict_int(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("integer required")
    return int(value)


class TrendRuntime:
    """Owns WebSocket-fed warm-up, lifecycle, verification workers and shutdown."""

    def __init__(
        self,
        *,
        enabled: bool,
        shadow: bool,
        evaluator: TrendEvaluator,
        policy: TrendLifecyclePolicy,
        verifier: TrendRestVerifier,
        sender: TrendSender,
        arbiter: ResourceArbiter,
        universe: Callable[[], frozenset[str]],
        worker_count: int = 4,
        queue_capacity: int = 100,
        rate_cap: RapidRateCap | None = None,
        verification_deadline_seconds: float = 8,
        policy_hash: str = "0" * 64,
    ) -> None:
        if (
            worker_count <= 0
            or worker_count > 4
            or verification_deadline_seconds <= 0
            or len(policy_hash) != 64
            or any(character not in "0123456789abcdefABCDEF" for character in policy_hash)
        ):
            raise ValueError("invalid trend runtime limits")
        policy.validate()
        self.enabled, self.shadow = enabled, shadow
        self._evaluator, self._policy, self._verifier, self._sender = (
            evaluator,
            policy,
            verifier,
            sender,
        )
        self._arbiter, self._universe = arbiter, universe
        self._worker_count, self._deadline = worker_count, verification_deadline_seconds
        self._policy_hash = policy_hash.lower()
        self._queue, self._buffers, self._states = (
            TrendPendingQueue(queue_capacity),
            TrendClosedCandleBuffer(),
            TrendStateStore(),
        )
        self._rate = rate_cap or RapidRateCap(limit=6)
        self._wake, self._stop = asyncio.Event(), asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._counters = TrendRuntimeCounters()

    def validate_composition(
        self,
        *,
        alert_enabled: bool,
        shadow_enabled: bool,
        policy_hash: str | None,
        arbiter: ResourceArbiter,
    ) -> None:
        """Reject mode, artifact or resource-isolation injection mismatches."""
        if not self.enabled or self.shadow != shadow_enabled or alert_enabled == shadow_enabled:
            raise ValueError("trend runtime mode does not match validated settings")
        if alert_enabled and (policy_hash is None or policy_hash.lower() != self._policy_hash):
            raise ValueError("trend runtime policy hash does not match the approved artifact")
        if self._arbiter is not arbiter:
            raise ValueError("trend runtime must share the periodic resource arbiter")

    def health_snapshot(self) -> TrendRuntimeHealth:
        return TrendRuntimeHealth(
            self.enabled,
            bool(self._tasks),
            self._buffers.generation,
            len(self._queue),
            self._counters,
        )

    def reset_generation(self, generation: int) -> None:
        self._buffers.reset_generation(generation)
        self._queue.invalidate_generation(generation)
        self._counters = replace(
            self._counters, generation_resets=self._counters.generation_resets + 1
        )

    async def on_frame(self, payload: str | bytes | dict[str, Any]) -> TrendRuntimeReason | None:
        if not self.enabled:
            return None
        try:
            candle = parse_closed_kline_frame(payload)
        except ValueError:
            self._counters = replace(
                self._counters, invalid_frames=self._counters.invalid_frames + 1
            )
            return TrendRuntimeReason.INVALID_FRAME
        if candle is None:
            return TrendRuntimeReason.OPEN_CANDLE
        warmed = self._buffers.ingest(candle, universe=self._universe())
        self._counters = replace(self._counters, closed_candles=self._counters.closed_candles + 1)
        if warmed is None:
            self._counters = replace(self._counters, warmups=self._counters.warmups + 1)
            return TrendRuntimeReason.WARMING_UP
        evaluated = self._evaluator(warmed, self._buffers.generation)
        if evaluated is None:
            return None
        candidate, evidence = evaluated.candidate, evaluated.evidence
        if (
            candidate.generation != self._buffers.generation
            or evidence.generation != candidate.generation
        ):
            return TrendRuntimeReason.GENERATION_CHANGED
        current = self._states.get(candidate.symbol, candidate.generation)
        projected = advance_lifecycle(current, evidence, self._policy)
        if (
            projected.phase in (TrendPhase.CONFIRMED_UP, TrendPhase.CONFIRMED_DOWN)
            and current.phase is TrendPhase.FORMING
        ):
            ready = replace(candidate, confirmation_ready=True)
            if self.shadow:
                self._states.compare_and_set(current.version, replace(projected, alert_sent=False))
            else:
                self._queue.put(ready)
                self._wake.set()
        else:
            self._states.compare_and_set(current.version, projected)
        self._counters = replace(self._counters, candidates=self._counters.candidates + 1)
        return None

    async def start(self) -> None:
        if not self.enabled or self._tasks:
            return
        self._stop.clear()
        self._tasks = [asyncio.create_task(self._worker()) for _ in range(self._worker_count)]

    async def shutdown(self, timeout_seconds: float = 10) -> None:
        self._stop.set()
        self._wake.set()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout_seconds)

    async def _worker(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            if len(self._queue) == 0:
                if len(self._queue) == 0:
                    await self._wake.wait()
                continue
            processed = await self.process_one()
            if not processed and len(self._queue) > 0:
                # The remaining item is leased by another worker. Sleep until that
                # worker completes or releases it. A bounded timeout also resumes
                # after periodic work starts allowing background work again.
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=0.05)

    async def process_one(self, *, enforce_timeout: bool = True) -> bool:
        """Process one queued candidate; the non-timeout path enables deterministic tests."""
        lease = self._queue.lease()
        if lease is None:
            return False
        notify_peers = True
        try:
            async with self._arbiter.background_slot() as allowed:
                if not allowed:
                    self._queue.release(lease)
                    notify_peers = False
                    return False
                verification = self._verifier.verify(lease.candidate)
                result = (
                    await asyncio.wait_for(verification, self._deadline)
                    if enforce_timeout
                    else await verification
                )
            if result.verification is None or not self._queue.is_current(lease):
                self._counters = replace(self._counters, rejected=self._counters.rejected + 1)
                self._queue.complete(lease)
                return True
            self._counters = replace(self._counters, verified=self._counters.verified + 1)
            if not await self._rate.reserve():
                self._queue.complete(lease)
                return True
            if self._buffers.generation != lease.candidate.generation or not self._queue.is_current(
                lease
            ):
                self._queue.complete(lease)
                return True
            expected = self._states.get(lease.candidate.symbol, lease.candidate.generation)
            projected = advance_lifecycle(
                expected,
                TrendEvidence(
                    lease.candidate.direction, lease.candidate.score, lease.candidate.generation
                ),
                self._policy,
            )
            delivery = await self._sender.send(
                render_trend_alert(result.verification),
                deadline=BatchDeadline.after(self._deadline),
            )
            if commit_trend_delivery(
                delivery, state=self._states, expected=expected, projected=projected
            ):
                self._counters = replace(self._counters, delivered=self._counters.delivered + 1)
            self._queue.complete(lease)
            return True
        except asyncio.CancelledError:
            self._queue.release(lease)
            raise
        except Exception:
            self._counters = replace(self._counters, rejected=self._counters.rejected + 1)
            self._queue.complete(lease)
            return True
        finally:
            # Wake idle peers after complete/release/generation invalidation.
            if notify_peers:
                self._wake.set()
