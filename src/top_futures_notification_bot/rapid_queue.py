"""Deterministic bounded priority/coalescing queue for Rapid pending events."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from .domain import ReasonCode
from .rapid_detection import RapidDirection, RapidLevel, RapidPendingEvent

RapidQueueKey = tuple[str, RapidDirection, RapidLevel]


@dataclass(frozen=True, slots=True)
class RapidLease:
    key: RapidQueueKey
    version: int
    event: RapidPendingEvent


@dataclass(frozen=True, slots=True)
class QueueOfferResult:
    accepted: bool
    reason: ReasonCode | None
    evicted: RapidQueueKey | None = None


@dataclass(slots=True)
class RapidQueueCounters:
    coalesced: int = 0
    dropped: int = 0
    evicted: int = 0


class RapidPendingQueue:
    def __init__(self, capacity: int = 100) -> None:
        if capacity <= 0:
            raise ValueError("queue capacity must be positive")
        self.capacity = capacity
        self._pending: dict[RapidQueueKey, tuple[int, RapidPendingEvent]] = {}
        self._leased: dict[RapidQueueKey, tuple[int, RapidPendingEvent]] = {}
        self._versions: dict[RapidQueueKey, int] = {}
        self.counters = RapidQueueCounters()

    def offer(self, event: RapidPendingEvent) -> QueueOfferResult:
        key = (event.symbol, event.direction, event.level)
        existing = self._pending.get(key)
        if existing is not None or key in self._leased:
            prior_event = existing[1] if existing is not None else self._leased[key][1]
            newest = max((prior_event, event), key=self._recency_key)
            merged = replace(
                newest, max_abs_return=max(prior_event.max_abs_return, event.max_abs_return)
            )
            is_newer = self._recency_key(event) > self._recency_key(prior_event)
            if existing is not None:
                version = self._versions[key] + (1 if is_newer else 0)
                self._pending[key] = (version, merged)
                self._versions[key] = version
            elif is_newer:
                version = self._versions[key] + 1
                self._pending[key] = (version, merged)
                self._versions[key] = version
            else:
                leased_version = self._leased[key][0]
                self._leased[key] = (leased_version, merged)
            self.counters.coalesced += 1
            return QueueOfferResult(True, ReasonCode.RAPID_COALESCED)

        if self.depth >= self.capacity:
            evicted = self._lowest_pending_extreme()
            if event.level is not RapidLevel.CRITICAL or evicted is None:
                self.counters.dropped += 1
                return QueueOfferResult(False, ReasonCode.RAPID_QUEUE_FULL)
            del self._pending[evicted]
            del self._versions[evicted]
            self.counters.evicted += 1
            version = 1
            self._pending[key] = (version, event)
            self._versions[key] = version
            return QueueOfferResult(True, ReasonCode.RAPID_EVICTED_FOR_CRITICAL, evicted)

        self._pending[key] = (1, event)
        self._versions[key] = 1
        return QueueOfferResult(True, None)

    def lease(self) -> RapidLease | None:
        if not self._pending:
            return None
        key = min(self._pending, key=lambda item: self._priority(self._pending[item][1]))
        version, event = self._pending.pop(key)
        self._leased[key] = (version, event)
        return RapidLease(key, version, event)

    def is_current(self, lease: RapidLease) -> bool:
        leased = self._leased.get(lease.key)
        return (
            leased is not None
            and leased[0] == lease.version
            and self._versions.get(lease.key) == lease.version
        )

    def complete(self, lease: RapidLease) -> bool:
        leased = self._leased.get(lease.key)
        if leased is None or leased[0] != lease.version:
            return False
        del self._leased[lease.key]
        if lease.key not in self._pending:
            self._versions.pop(lease.key, None)
        return True

    def release(self, lease: RapidLease) -> bool:
        """Return an unchanged lease to pending without changing its version or depth."""
        leased = self._leased.get(lease.key)
        if leased is None or leased[0] != lease.version:
            return False
        del self._leased[lease.key]
        if lease.key in self._pending:
            # A newer coalesced version already owns the key; retire only the stale lease.
            return True
        self._pending[lease.key] = leased
        return True

    def invalidate_all(self) -> None:
        """Reconnect boundary: no observation from the prior generation may survive."""
        self._pending.clear()
        self._leased.clear()
        self._versions.clear()

    def peak_magnitude(self, key: RapidQueueKey) -> Decimal | None:
        entry = self._pending.get(key) or self._leased.get(key)
        return entry[1].max_abs_return if entry is not None else None

    def retain_symbols(self, symbols: frozenset[str]) -> None:
        for key in tuple(self._pending):
            if key[0] not in symbols:
                del self._pending[key]
                self._versions.pop(key, None)
        for key in tuple(self._leased):
            if key[0] not in symbols:
                del self._leased[key]
                self._versions.pop(key, None)

    def _lowest_pending_extreme(self) -> RapidQueueKey | None:
        candidates = [
            key for key, (_, event) in self._pending.items() if event.level is RapidLevel.EXTREME
        ]
        if not candidates:
            return None
        return min(
            candidates,
            key=lambda key: (
                abs(self._pending[key][1].return_60s),
                -self._pending[key][1].current.event_time_ms,
                key[0],
                key[1].value,
                key[2].value,
            ),
        )

    @staticmethod
    def _priority(event: RapidPendingEvent) -> tuple[int, Decimal, int, str, str, str]:
        return (
            -event.level.rank,
            -abs(event.return_60s),
            event.current.event_time_ms,
            event.symbol,
            event.direction.value,
            event.level.value,
        )

    @staticmethod
    def _recency_key(
        event: RapidPendingEvent,
    ) -> tuple[int, Decimal, Decimal, tuple[int, int, int]]:
        return (
            event.current.event_time_ms,
            event.current.price,
            event.return_60s,
            event.confirmation_times_ms,
        )

    @property
    def depth(self) -> int:
        return len(set(self._pending) | set(self._leased))
