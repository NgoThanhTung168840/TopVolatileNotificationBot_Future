"""Pure immutable Rapid alert cooldown/reset/upgrade projection."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType

from .rapid_detection import RapidDirection, RapidLevel, RapidPendingEvent

RapidStateKey = tuple[str, RapidDirection]


class RapidStateAction(StrEnum):
    SEND_NEW = "SEND_NEW"
    SEND_UPGRADE = "SEND_UPGRADE"
    SUPPRESS = "SUPPRESS"
    RESET = "RESET"
    HOLD = "HOLD"


@dataclass(frozen=True, slots=True)
class RapidCommittedState:
    symbol: str
    direction: RapidDirection
    sent_level: RapidLevel
    sent_time_ms: int
    cooldown_deadline_ms: int
    reset_seen: bool = False


@dataclass(frozen=True, slots=True)
class RapidStateProjection:
    action: RapidStateAction
    states: Mapping[RapidStateKey, RapidCommittedState]
    base_version: int = 0


def project_alert(
    states: Mapping[RapidStateKey, RapidCommittedState],
    event: RapidPendingEvent,
    *,
    sent_time_ms: int,
    cooldown_ms: int,
    base_version: int = 0,
) -> RapidStateProjection:
    key = (event.symbol, event.direction)
    previous = states.get(key)
    if previous is not None and not (
        previous.sent_level is RapidLevel.EXTREME and event.level is RapidLevel.CRITICAL
    ):
        return RapidStateProjection(
            RapidStateAction.SUPPRESS, MappingProxyType(dict(states)), base_version
        )
    next_states = dict(states)
    next_states[key] = RapidCommittedState(
        event.symbol,
        event.direction,
        event.level,
        sent_time_ms,
        sent_time_ms + cooldown_ms,
        False,
    )
    action = RapidStateAction.SEND_NEW if previous is None else RapidStateAction.SEND_UPGRADE
    return RapidStateProjection(action, MappingProxyType(next_states), base_version)


def project_reset(
    states: Mapping[RapidStateKey, RapidCommittedState],
    *,
    symbol: str,
    direction: RapidDirection,
    observed_abs_return: Decimal,
    now_ms: int,
    base_version: int = 0,
) -> RapidStateProjection:
    magnitude = observed_abs_return
    if not magnitude.is_finite() or magnitude < 0:
        raise ValueError("observed_abs_return must be a non-negative finite Decimal")
    key = (symbol, direction)
    previous = states.get(key)
    if previous is None:
        return RapidStateProjection(
            RapidStateAction.HOLD, MappingProxyType(dict(states)), base_version
        )
    next_states = dict(states)
    if magnitude < Decimal("7") and not previous.reset_seen:
        previous = RapidCommittedState(
            previous.symbol,
            previous.direction,
            previous.sent_level,
            previous.sent_time_ms,
            previous.cooldown_deadline_ms,
            True,
        )
        next_states[key] = previous
    if now_ms < previous.cooldown_deadline_ms or not previous.reset_seen:
        return RapidStateProjection(
            RapidStateAction.HOLD, MappingProxyType(next_states), base_version
        )
    del next_states[key]
    return RapidStateProjection(RapidStateAction.RESET, MappingProxyType(next_states), base_version)


@dataclass(frozen=True, slots=True)
class RapidStateSnapshot:
    version: int
    states: Mapping[RapidStateKey, RapidCommittedState]


class RapidStateStore:
    """In-memory CAS store; projection alone never mutates committed state."""

    def __init__(self) -> None:
        self._version = 0
        self._states: Mapping[RapidStateKey, RapidCommittedState] = MappingProxyType({})

    def snapshot(self) -> RapidStateSnapshot:
        return RapidStateSnapshot(self._version, MappingProxyType(dict(self._states)))

    def commit(self, projection: RapidStateProjection) -> bool:
        if projection.base_version != self._version:
            return False
        self._states = MappingProxyType(dict(projection.states))
        self._version += 1
        return True


def apply_reset_observation(
    store: RapidStateStore,
    *,
    symbol: str,
    observed_abs_return: Decimal,
    now_ms: int,
    maximum_attempts: int = 4,
) -> bool:
    """CAS-project one low-volatility observation across both directional keys."""
    if maximum_attempts <= 0:
        raise ValueError("maximum_attempts must be positive")
    for direction in (RapidDirection.UP, RapidDirection.DOWN):
        committed = False
        for _ in range(maximum_attempts):
            snapshot = store.snapshot()
            projection = project_reset(
                snapshot.states,
                symbol=symbol,
                direction=direction,
                observed_abs_return=observed_abs_return,
                now_ms=now_ms,
                base_version=snapshot.version,
            )
            if dict(projection.states) == dict(snapshot.states):
                committed = True
                break
            if store.commit(projection):
                committed = True
                break
        if not committed:
            return False
    return True
