"""Bounded coalescing queue for short-term trend candidates."""

from __future__ import annotations

from dataclasses import dataclass

from .trend_features import TrendDirection


@dataclass(frozen=True, slots=True)
class TrendCandidate:
    symbol: str
    direction: TrendDirection
    evaluation_time_ms: int
    generation: int
    score: float
    policy_hash: str
    final_open_time_ms: int
    candle_close_time_ms: int
    confirmation_ready: bool = False

    def __post_init__(self) -> None:
        timestamps = (self.evaluation_time_ms, self.final_open_time_ms, self.candle_close_time_ms)
        if (
            not self.symbol.isupper()
            or self.direction is TrendDirection.NEUTRAL
            or any(isinstance(value, bool) or not isinstance(value, int) for value in timestamps)
            or self.evaluation_time_ms < 0
            or self.final_open_time_ms < 0
            or self.candle_close_time_ms != self.final_open_time_ms + 60_000 - 1
            or self.evaluation_time_ms < self.candle_close_time_ms
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 0
            or not 0 <= self.score <= 100
            or len(self.policy_hash) != 64
            or any(character not in "0123456789abcdefABCDEF" for character in self.policy_hash)
        ):
            raise ValueError("invalid trend candidate")


@dataclass(frozen=True, slots=True)
class TrendLease:
    candidate: TrendCandidate
    version: int


class TrendPendingQueue:
    def __init__(self, capacity: int = 100) -> None:
        if capacity <= 0 or capacity > 100:
            raise ValueError("capacity must be within [1, 100]")
        self._capacity = capacity
        self._items: dict[str, tuple[TrendCandidate, int]] = {}
        self._leased: set[str] = set()

    @staticmethod
    def _priority(item: TrendCandidate) -> tuple[int, float, int, str]:
        return (int(item.confirmation_ready), item.score, item.evaluation_time_ms, item.symbol)

    def put(self, item: TrendCandidate) -> bool:
        old = self._items.get(item.symbol)
        if old is not None:
            candidate, version = old
            if item.generation < candidate.generation or (
                item.generation == candidate.generation
                and item.evaluation_time_ms <= candidate.evaluation_time_ms
            ):
                return False
            self._items[item.symbol] = (item, version + 1)
            return True
        if len(self._items) >= self._capacity:
            eligible = [
                (self._priority(candidate), symbol)
                for symbol, (candidate, _) in self._items.items()
                if symbol not in self._leased
            ]
            if not eligible:
                return False
            _, victim = min(eligible)
            if self._priority(item) <= self._priority(self._items[victim][0]):
                return False
            del self._items[victim]
        self._items[item.symbol] = (item, 1)
        return True

    def lease(self) -> TrendLease | None:
        available = [
            (self._priority(candidate), symbol, candidate, version)
            for symbol, (candidate, version) in self._items.items()
            if symbol not in self._leased
        ]
        if not available:
            return None
        _, symbol, candidate, version = max(available)
        self._leased.add(symbol)
        return TrendLease(candidate, version)

    def is_current(self, lease: TrendLease) -> bool:
        current = self._items.get(lease.candidate.symbol)
        return current is not None and current[1] == lease.version and current[0] == lease.candidate

    def release(self, lease: TrendLease) -> None:
        self._leased.discard(lease.candidate.symbol)

    def complete(self, lease: TrendLease) -> bool:
        if not self.is_current(lease):
            self.release(lease)
            return False
        del self._items[lease.candidate.symbol]
        self.release(lease)
        return True

    def invalidate_generation(self, generation: int) -> None:
        for symbol, (candidate, _) in tuple(self._items.items()):
            if candidate.generation != generation:
                del self._items[symbol]
                self._leased.discard(symbol)

    def __len__(self) -> int:
        return len(self._items)
