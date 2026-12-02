"""In-memory report rank/streak projection with explicit commit semantics."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class Movement(StrEnum):
    NEW = "NEW"
    UP = "UP"
    DOWN = "DOWN"
    HOLD = "HOLD"


@dataclass(frozen=True, slots=True)
class RankState:
    rank: int
    streak: int


@dataclass(frozen=True, slots=True)
class ProjectedRank:
    symbol: str
    rank: int
    movement: Movement
    streak: int


@dataclass(frozen=True, slots=True)
class StateProjection:
    base_version: int
    ranks: tuple[ProjectedRank, ...]


class ReportState:
    def __init__(self) -> None:
        self._committed: Mapping[str, RankState] = MappingProxyType({})
        self._version = 0

    @property
    def committed(self) -> Mapping[str, RankState]:
        return self._committed

    def project(self, symbols: tuple[str, ...]) -> StateProjection:
        if len(symbols) > 3 or len(set(symbols)) != len(symbols):
            raise ValueError("report state requires zero to three unique symbols")
        projected: list[ProjectedRank] = []
        for rank, symbol in enumerate(symbols, 1):
            previous = self._committed.get(symbol)
            if previous is None:
                movement, streak = Movement.NEW, 1
            elif rank < previous.rank:
                movement, streak = Movement.UP, previous.streak + 1
            elif rank > previous.rank:
                movement, streak = Movement.DOWN, previous.streak + 1
            else:
                movement, streak = Movement.HOLD, previous.streak + 1
            projected.append(ProjectedRank(symbol, rank, movement, streak))
        return StateProjection(self._version, tuple(projected))

    def commit(self, projection: StateProjection) -> None:
        if projection.base_version != self._version:
            raise RuntimeError("stale report state projection")
        self._committed = MappingProxyType(
            {item.symbol: RankState(item.rank, item.streak) for item in projection.ranks}
        )
        self._version += 1
