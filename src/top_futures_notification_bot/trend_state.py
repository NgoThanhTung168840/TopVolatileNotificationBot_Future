"""Deterministic short-term trend lifecycle, independent from legacy Rapid alerts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from .trend_features import TrendDirection


class TrendPhase(StrEnum):
    NEUTRAL = "NEUTRAL"
    FORMING = "FORMING"
    CONFIRMED_UP = "CONFIRMED_UP"
    CONFIRMED_DOWN = "CONFIRMED_DOWN"
    ACCELERATING = "ACCELERATING"
    WEAKENING = "WEAKENING"
    ENDED = "ENDED"


@dataclass(frozen=True, slots=True)
class TrendLifecyclePolicy:
    confirmation_evaluations: int
    acceleration_evaluations: int
    weakening_evaluations: int
    ending_evaluations: int
    rearm_evaluations: int
    score_threshold: float
    acceleration_threshold: float
    weakening_threshold: float

    def validate(self) -> None:
        counts = (
            self.confirmation_evaluations,
            self.acceleration_evaluations,
            self.weakening_evaluations,
            self.ending_evaluations,
            self.rearm_evaluations,
        )
        values = (self.score_threshold, self.acceleration_threshold, self.weakening_threshold)
        if any(isinstance(value, bool) or value <= 0 for value in counts):
            raise ValueError("lifecycle counts must be positive")
        if any(not 0 <= value <= 100 for value in values):
            raise ValueError("lifecycle thresholds must be within [0, 100]")
        if self.acceleration_threshold < self.score_threshold:
            raise ValueError("acceleration threshold must not be below confirmation")
        if self.weakening_threshold >= self.score_threshold:
            raise ValueError("weakening threshold must be below confirmation")


@dataclass(frozen=True, slots=True)
class TrendLifecycleState:
    symbol: str
    phase: TrendPhase = TrendPhase.NEUTRAL
    direction: TrendDirection = TrendDirection.NEUTRAL
    evidence_count: int = 0
    acceleration_count: int = 0
    weakening_count: int = 0
    rearm_count: int = 0
    version: int = 0
    generation: int = 0
    alert_sent: bool = False


@dataclass(frozen=True, slots=True)
class TrendEvidence:
    direction: TrendDirection
    score: float
    generation: int
    passes_structure: bool = True


def advance_lifecycle(
    state: TrendLifecycleState, evidence: TrendEvidence, policy: TrendLifecyclePolicy
) -> TrendLifecycleState:
    """Return the next state. Confirmation delivery is committed separately."""
    policy.validate()
    if not 0 <= evidence.score <= 100 or evidence.direction is TrendDirection.NEUTRAL:
        raise ValueError("evidence must be directional with a finite score")
    if evidence.generation != state.generation:
        return TrendLifecycleState(
            symbol=state.symbol, generation=evidence.generation, version=state.version + 1
        )
    phase = state.phase
    if phase is TrendPhase.NEUTRAL:
        if evidence.score < policy.score_threshold or not evidence.passes_structure:
            return state
        return replace(
            state,
            phase=TrendPhase.FORMING,
            direction=evidence.direction,
            evidence_count=1,
            version=state.version + 1,
        )
    if phase is TrendPhase.FORMING:
        if evidence.score < policy.score_threshold or not evidence.passes_structure:
            return replace(
                state,
                phase=TrendPhase.NEUTRAL,
                direction=TrendDirection.NEUTRAL,
                evidence_count=0,
                version=state.version + 1,
            )
        count = state.evidence_count + 1 if evidence.direction is state.direction else 1
        direction = evidence.direction
        if count >= policy.confirmation_evaluations:
            confirmed = (
                TrendPhase.CONFIRMED_UP
                if direction is TrendDirection.UP
                else TrendPhase.CONFIRMED_DOWN
            )
            return replace(
                state,
                phase=confirmed,
                direction=direction,
                evidence_count=count,
                acceleration_count=0,
                alert_sent=False,
                version=state.version + 1,
            )
        return replace(state, direction=direction, evidence_count=count, version=state.version + 1)
    if phase in (TrendPhase.CONFIRMED_UP, TrendPhase.CONFIRMED_DOWN, TrendPhase.ACCELERATING):
        # Opposite/weak evidence weakens first; it never flips an active trend.
        weak = (
            evidence.direction is not state.direction or evidence.score < policy.weakening_threshold
        )
        if weak or not evidence.passes_structure:
            count = state.weakening_count + 1
            if count >= policy.weakening_evaluations:
                return replace(
                    state,
                    phase=TrendPhase.WEAKENING,
                    acceleration_count=0,
                    weakening_count=count,
                    version=state.version + 1,
                )
            return replace(
                state, acceleration_count=0, weakening_count=count, version=state.version + 1
            )
        if evidence.score >= policy.acceleration_threshold:
            count = state.acceleration_count + 1
            if count >= policy.acceleration_evaluations:
                return replace(
                    state,
                    phase=TrendPhase.ACCELERATING,
                    acceleration_count=count,
                    weakening_count=0,
                    version=state.version + 1,
                )
            return replace(
                state, acceleration_count=count, weakening_count=0, version=state.version + 1
            )
        return replace(state, acceleration_count=0, weakening_count=0, version=state.version + 1)
    if phase is TrendPhase.WEAKENING:
        recovered = (
            evidence.direction is state.direction and evidence.score >= policy.score_threshold
        )
        if recovered and evidence.passes_structure:
            confirmed = (
                TrendPhase.CONFIRMED_UP
                if state.direction is TrendDirection.UP
                else TrendPhase.CONFIRMED_DOWN
            )
            return replace(
                state,
                phase=confirmed,
                acceleration_count=0,
                weakening_count=0,
                version=state.version + 1,
            )
        count = state.weakening_count + 1
        if count >= policy.ending_evaluations:
            return replace(
                state,
                phase=TrendPhase.ENDED,
                weakening_count=count,
                rearm_count=0,
                version=state.version + 1,
            )
        return replace(state, weakening_count=count, version=state.version + 1)
    # ENDED requires neutral/re-arm observations before any new direction can form.
    count = state.rearm_count + 1
    if count < policy.rearm_evaluations:
        return replace(state, rearm_count=count, version=state.version + 1)
    return TrendLifecycleState(
        symbol=state.symbol, generation=state.generation, version=state.version + 1
    )


class TrendStateStore:
    """Single-symbol CAS store preventing stale verification commits."""

    def __init__(self) -> None:
        self._states: dict[str, TrendLifecycleState] = {}

    def get(self, symbol: str, generation: int) -> TrendLifecycleState:
        return self._states.get(symbol, TrendLifecycleState(symbol=symbol, generation=generation))

    def compare_and_set(self, expected_version: int, value: TrendLifecycleState) -> bool:
        current = self.get(value.symbol, value.generation)
        if current.version != expected_version or current.generation != value.generation:
            return False
        self._states[value.symbol] = value
        return True

    def mark_alert_sent(self, symbol: str, generation: int, expected_version: int) -> bool:
        current = self.get(symbol, generation)
        if current.version != expected_version or current.generation != generation:
            return False
        self._states[symbol] = replace(current, alert_sent=True, version=current.version + 1)
        return True

    def commit_delivered_confirmation(
        self, expected: TrendLifecycleState, projected: TrendLifecycleState
    ) -> bool:
        """Atomically commit confirmation and delivery after Telegram success."""
        if projected.phase not in (TrendPhase.CONFIRMED_UP, TrendPhase.CONFIRMED_DOWN):
            raise ValueError("delivery projection must be a confirmation")
        expected_phase = (
            TrendPhase.CONFIRMED_UP
            if projected.direction is TrendDirection.UP
            else TrendPhase.CONFIRMED_DOWN
            if projected.direction is TrendDirection.DOWN
            else None
        )
        if (
            projected.symbol != expected.symbol
            or projected.generation != expected.generation
            or projected.version != expected.version + 1
            or projected.phase is not expected_phase
            or projected.alert_sent
        ):
            return False
        current = self.get(expected.symbol, expected.generation)
        if current != expected:
            return False
        self._states[expected.symbol] = replace(
            projected, alert_sent=True, version=expected.version + 1
        )
        return True
