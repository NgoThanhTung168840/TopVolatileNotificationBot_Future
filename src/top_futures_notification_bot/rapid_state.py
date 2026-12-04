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


@dataclass(frozen=True, slots=True)
class RapidStateProjection:
    action: RapidStateAction
    states: Mapping[RapidStateKey, RapidCommittedState]


def project_alert(
    states: Mapping[RapidStateKey, RapidCommittedState],
    event: RapidPendingEvent,
    *,
    sent_time_ms: int,
    cooldown_ms: int,
) -> RapidStateProjection:
    key = (event.symbol, event.direction)
    previous = states.get(key)
    if previous is not None and not (
        previous.sent_level is RapidLevel.EXTREME and event.level is RapidLevel.CRITICAL
    ):
        return RapidStateProjection(RapidStateAction.SUPPRESS, MappingProxyType(dict(states)))
    next_states = dict(states)
    next_states[key] = RapidCommittedState(
        event.symbol,
        event.direction,
        event.level,
        sent_time_ms,
        sent_time_ms + cooldown_ms,
    )
    action = RapidStateAction.SEND_NEW if previous is None else RapidStateAction.SEND_UPGRADE
    return RapidStateProjection(action, MappingProxyType(next_states))


def project_reset(
    states: Mapping[RapidStateKey, RapidCommittedState],
    *,
    symbol: str,
    direction: RapidDirection,
    observed_abs_return: Decimal,
    now_ms: int,
) -> RapidStateProjection:
    magnitude = observed_abs_return
    if not magnitude.is_finite() or magnitude < 0:
        raise ValueError("observed_abs_return must be a non-negative finite Decimal")
    key = (symbol, direction)
    previous = states.get(key)
    if previous is None:
        return RapidStateProjection(RapidStateAction.HOLD, MappingProxyType(dict(states)))
    if now_ms < previous.cooldown_deadline_ms or magnitude >= Decimal("7"):
        return RapidStateProjection(RapidStateAction.HOLD, MappingProxyType(dict(states)))
    next_states = dict(states)
    del next_states[key]
    return RapidStateProjection(RapidStateAction.RESET, MappingProxyType(next_states))
