"""Pure bounded rolling-window and confirmation engine for Rapid Move R2."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from .domain import ReasonCode
from .rapid_event_parser import RapidPriceObservation


class RapidDirection(StrEnum):
    UP = "UP"
    DOWN = "DOWN"


class RapidLevel(StrEnum):
    EXTREME = "EXTREME"
    CRITICAL = "CRITICAL"

    @property
    def rank(self) -> int:
        return 2 if self is RapidLevel.CRITICAL else 1


@dataclass(frozen=True, slots=True)
class NormalizationResult:
    observation: RapidPriceObservation | None
    reason: ReasonCode | None


@dataclass(frozen=True, slots=True)
class RapidWindowEvaluation:
    current: RapidPriceObservation
    reference_60s: RapidPriceObservation
    reference_30s: RapidPriceObservation | None
    return_60s: Decimal
    return_30s: Decimal | None
    direction: RapidDirection
    level: RapidLevel | None


@dataclass(frozen=True, slots=True)
class WindowResult:
    evaluation: RapidWindowEvaluation | None
    reason: ReasonCode | None


@dataclass(frozen=True, slots=True)
class RapidPendingEvent:
    symbol: str
    direction: RapidDirection
    level: RapidLevel
    current: RapidPriceObservation
    reference_60s: RapidPriceObservation
    reference_30s: RapidPriceObservation | None
    return_60s: Decimal
    return_30s: Decimal | None
    confirmation_times_ms: tuple[int, int, int]
    max_abs_return: Decimal


class RapidRingBuffers:
    """Per-symbol event-time deques bounded by retention and hard item cap."""

    def __init__(
        self,
        *,
        item_cap: int = 120,
        window_ms: int = 60_000,
        reference_tolerance_ms: int = 10_000,
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        future_tolerance_ms: int = 5_000,
    ) -> None:
        if item_cap < 2 or window_ms <= 0 or reference_tolerance_ms < 0 or future_tolerance_ms < 0:
            raise ValueError("invalid rapid ring policy")
        self._item_cap = item_cap
        self._window_ms = window_ms
        self._tolerance_ms = reference_tolerance_ms
        self._now_ms = now_ms
        self._future_tolerance_ms = future_tolerance_ms
        self._buffers: dict[str, deque[RapidPriceObservation]] = {}
        self._last: dict[str, RapidPriceObservation] = {}

    def accept(self, observation: RapidPriceObservation) -> NormalizationResult:
        if observation.event_time_ms > self._now_ms() + self._future_tolerance_ms:
            return NormalizationResult(None, ReasonCode.RAPID_FUTURE_EVENT)
        previous = self._last.get(observation.symbol)
        if previous is not None:
            if (
                observation.event_time_ms == previous.event_time_ms
                and observation.price == previous.price
            ):
                return NormalizationResult(None, ReasonCode.RAPID_DUPLICATE_EVENT)
            if observation.event_time_ms <= previous.event_time_ms:
                return NormalizationResult(None, ReasonCode.RAPID_OUT_OF_ORDER)
        buffer = self._buffers.setdefault(observation.symbol, deque())
        buffer.append(observation)
        self._last[observation.symbol] = observation
        retention_cutoff = observation.event_time_ms - (self._window_ms + self._tolerance_ms)
        while buffer and buffer[0].event_time_ms < retention_cutoff:
            buffer.popleft()
        while len(buffer) > self._item_cap:
            buffer.popleft()
        return NormalizationResult(observation, None)

    def evaluate(self, current: RapidPriceObservation) -> WindowResult:
        buffer = self._buffers.get(current.symbol)
        if not buffer or self._last.get(current.symbol) != current:
            return WindowResult(None, ReasonCode.RAPID_REFERENCE_MISSING)
        reference_60 = self._reference(buffer, current.event_time_ms - 60_000)
        if reference_60 is None:
            return WindowResult(None, ReasonCode.RAPID_WARMING_UP)
        reference_30 = self._reference(buffer, current.event_time_ms - 30_000)
        return_60 = _return_percent(current.price, reference_60.price)
        return_30 = (
            _return_percent(current.price, reference_30.price) if reference_30 is not None else None
        )
        direction = RapidDirection.UP if return_60 >= 0 else RapidDirection.DOWN
        magnitude = abs(return_60)
        level = (
            RapidLevel.CRITICAL
            if magnitude >= Decimal("20")
            else RapidLevel.EXTREME
            if magnitude >= Decimal("15")
            else None
        )
        return WindowResult(
            RapidWindowEvaluation(
                current,
                reference_60,
                reference_30,
                return_60,
                return_30,
                direction,
                level,
            ),
            None if level is not None else ReasonCode.RAPID_BELOW_THRESHOLD,
        )

    def _reference(
        self, buffer: deque[RapidPriceObservation], cutoff_ms: int
    ) -> RapidPriceObservation | None:
        candidate: RapidPriceObservation | None = None
        for observation in buffer:
            if observation.event_time_ms > cutoff_ms:
                break
            candidate = observation
        if candidate is None or cutoff_ms - candidate.event_time_ms > self._tolerance_ms:
            return None
        return candidate

    def clear(self) -> None:
        self._buffers.clear()
        self._last.clear()

    def retain_active(self, symbols: frozenset[str], *, minimum_event_time_ms: int) -> None:
        for symbol in tuple(self._buffers):
            last = self._last[symbol]
            if symbol not in symbols or last.event_time_ms < minimum_event_time_ms:
                del self._buffers[symbol]
                del self._last[symbol]

    def size(self, symbol: str) -> int:
        return len(self._buffers.get(symbol, ()))

    @property
    def symbol_count(self) -> int:
        return len(self._buffers)


def _return_percent(current: Decimal, reference: Decimal) -> Decimal:
    return (current - reference) / reference * Decimal("100")


@dataclass(slots=True)
class _Confirmation:
    direction: RapidDirection
    level: RapidLevel
    evaluations: list[RapidWindowEvaluation]


class RapidConfirmationTracker:
    def __init__(self, *, required_updates: int = 3, timeout_ms: int = 10_000) -> None:
        if required_updates != 3 or timeout_ms <= 0:
            raise ValueError("R2 baseline requires three updates and positive timeout")
        self._timeout_ms = timeout_ms
        self._pending: dict[str, _Confirmation] = {}
        self.resets = 0

    def observe(self, evaluation: RapidWindowEvaluation) -> RapidPendingEvent | None:
        symbol = evaluation.current.symbol
        if evaluation.level is None:
            self._reset(symbol)
            return None
        pending = self._pending.get(symbol)
        if pending is None or self._must_restart(pending, evaluation):
            if pending is not None:
                self.resets += 1
            self._pending[symbol] = _Confirmation(
                evaluation.direction, evaluation.level, [evaluation]
            )
            return None
        if evaluation.level.rank > pending.level.rank:
            pending.level = evaluation.level
            pending.evaluations = [evaluation]
            return None
        pending.evaluations.append(evaluation)
        if len(pending.evaluations) < 3:
            return None
        evidence = tuple(item.current.event_time_ms for item in pending.evaluations[-3:])
        event = RapidPendingEvent(
            symbol,
            pending.direction,
            pending.level,
            evaluation.current,
            evaluation.reference_60s,
            evaluation.reference_30s,
            evaluation.return_60s,
            evaluation.return_30s,
            (evidence[0], evidence[1], evidence[2]),
            max(abs(item.return_60s) for item in pending.evaluations),
        )
        del self._pending[symbol]
        return event

    def _must_restart(self, pending: _Confirmation, evaluation: RapidWindowEvaluation) -> bool:
        last = pending.evaluations[-1]
        return (
            evaluation.direction is not pending.direction
            or evaluation.current.event_time_ms <= last.current.event_time_ms
            or evaluation.current.event_time_ms - pending.evaluations[0].current.event_time_ms
            > self._timeout_ms
            or evaluation.level is None
            or evaluation.level.rank < pending.level.rank
        )

    def _reset(self, symbol: str) -> None:
        if self._pending.pop(symbol, None) is not None:
            self.resets += 1

    def clear(self) -> None:
        self._pending.clear()

    def retain_symbols(self, symbols: frozenset[str]) -> None:
        for symbol in tuple(self._pending):
            if symbol not in symbols:
                del self._pending[symbol]


@dataclass(frozen=True, slots=True)
class RapidDetectionResult:
    normalization: NormalizationResult
    window: WindowResult | None
    pending: RapidPendingEvent | None


class RapidDetectionEngine:
    """Pure coordinator; reconnect resets transient detection state only."""

    def __init__(self, ring: RapidRingBuffers, confirmation: RapidConfirmationTracker) -> None:
        self.ring = ring
        self.confirmation = confirmation

    def process(self, observation: RapidPriceObservation) -> RapidDetectionResult:
        normalized = self.ring.accept(observation)
        if normalized.observation is None:
            return RapidDetectionResult(normalized, None, None)
        window = self.ring.evaluate(observation)
        pending = (
            self.confirmation.observe(window.evaluation) if window.evaluation is not None else None
        )
        return RapidDetectionResult(normalized, window, pending)

    def reset_generation(self) -> None:
        self.ring.clear()
        self.confirmation.clear()

    def retain_symbols(self, symbols: frozenset[str], *, minimum_event_time_ms: int) -> None:
        self.ring.retain_active(symbols, minimum_event_time_ms=minimum_event_time_ms)
        self.confirmation.retain_symbols(symbols)
