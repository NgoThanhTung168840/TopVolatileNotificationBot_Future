from __future__ import annotations

from dataclasses import replace

import pytest

from top_futures_notification_bot.config import ConfigurationError, Settings
from top_futures_notification_bot.trend_features import TrendDirection
from top_futures_notification_bot.trend_queue import TrendCandidate, TrendPendingQueue
from top_futures_notification_bot.trend_state import (
    TrendEvidence,
    TrendLifecyclePolicy,
    TrendLifecycleState,
    TrendPhase,
    TrendStateStore,
    advance_lifecycle,
)

HASH = "a" * 64


def candidate(
    symbol: str, score: float, time: int, *, ready: bool = False, generation: int = 1
) -> TrendCandidate:
    return TrendCandidate(symbol, TrendDirection.UP, time, generation, score, HASH, ready)


@pytest.fixture
def policy() -> TrendLifecyclePolicy:
    return TrendLifecyclePolicy(3, 2, 2, 4, 2, 70, 90, 50)


def test_confirmation_requires_consecutive_evidence(policy: TrendLifecyclePolicy) -> None:
    state = TrendLifecycleState("ABCUSDT", generation=1)
    evidence = TrendEvidence(TrendDirection.UP, 80, 1)
    state = advance_lifecycle(state, evidence, policy)
    assert state.phase is TrendPhase.FORMING
    state = advance_lifecycle(state, evidence, policy)
    assert state.phase is TrendPhase.FORMING
    state = advance_lifecycle(state, evidence, policy)
    assert state.phase is TrendPhase.CONFIRMED_UP
    assert not state.alert_sent


def test_single_opposite_observation_never_flips(policy: TrendLifecyclePolicy) -> None:
    state = TrendLifecycleState("ABCUSDT", TrendPhase.CONFIRMED_UP, TrendDirection.UP, generation=1)
    result = advance_lifecycle(state, TrendEvidence(TrendDirection.DOWN, 80, 1), policy)
    assert result.direction is TrendDirection.UP
    assert result.phase is TrendPhase.CONFIRMED_UP


def test_weakening_end_and_rearm_before_opposite_forming(policy: TrendLifecyclePolicy) -> None:
    state = TrendLifecycleState("ABCUSDT", TrendPhase.CONFIRMED_UP, TrendDirection.UP, generation=1)
    down = TrendEvidence(TrendDirection.DOWN, 80, 1)
    state = advance_lifecycle(state, down, policy)
    state = advance_lifecycle(state, down, policy)
    assert state.phase is TrendPhase.WEAKENING
    state = advance_lifecycle(state, down, policy)
    state = advance_lifecycle(state, down, policy)
    assert state.phase is TrendPhase.ENDED
    state = advance_lifecycle(state, down, policy)
    assert state.phase is TrendPhase.ENDED
    state = advance_lifecycle(state, down, policy)
    assert state.phase is TrendPhase.NEUTRAL
    state = advance_lifecycle(state, down, policy)
    assert state.phase is TrendPhase.FORMING


def test_generation_change_invalidates_state(policy: TrendLifecyclePolicy) -> None:
    old = TrendLifecycleState("ABCUSDT", TrendPhase.FORMING, TrendDirection.UP, 2, generation=1)
    new = advance_lifecycle(old, TrendEvidence(TrendDirection.UP, 90, 2), policy)
    assert new.phase is TrendPhase.NEUTRAL and new.generation == 2


def test_cas_rejects_stale_commit_and_marks_delivery_once() -> None:
    store = TrendStateStore()
    initial = store.get("ABCUSDT", 1)
    projected = replace(
        initial, phase=TrendPhase.CONFIRMED_UP, direction=TrendDirection.UP, version=1
    )
    assert store.compare_and_set(0, projected)
    assert not store.compare_and_set(0, projected)
    assert store.mark_alert_sent("ABCUSDT", 1, 1)
    assert not store.mark_alert_sent("ABCUSDT", 1, 1)


def test_queue_coalesces_and_stale_lease_cannot_complete() -> None:
    queue = TrendPendingQueue(2)
    assert queue.put(candidate("AAAUSDT", 70, 1))
    lease = queue.lease()
    assert lease is not None
    assert queue.put(candidate("AAAUSDT", 80, 2))
    assert not queue.complete(lease)
    current = queue.lease()
    assert current is not None and current.candidate.score == 80


def test_queue_bounded_priority_and_generation_invalidation() -> None:
    queue = TrendPendingQueue(2)
    queue.put(candidate("AAAUSDT", 70, 1))
    queue.put(candidate("BBBUSDT", 71, 1))
    assert queue.put(candidate("CCCUSDT", 90, 1, ready=True))
    assert len(queue) == 2
    queue.invalidate_generation(2)
    assert len(queue) == 0


def test_trend_config_defaults_off_and_production_requires_artifact() -> None:
    settings = Settings.from_env({})
    assert not settings.trend_alert_enabled and not settings.trend_shadow_enabled
    with pytest.raises(ConfigurationError, match="frozen T2"):
        Settings.from_env({"TREND_ALERT_ENABLED": "true"})
    enabled = Settings.from_env(
        {
            "TREND_ALERT_ENABLED": "true",
            "TREND_CALIBRATION_ARTIFACT_PATH": "policy.json",
            "TREND_CALIBRATION_ARTIFACT_SHA256": HASH,
        }
    )
    assert enabled.trend_alert_enabled


@pytest.mark.parametrize("direction", [TrendDirection.UP, TrendDirection.DOWN])
def test_directional_lifecycle_is_symmetric(
    policy: TrendLifecyclePolicy, direction: TrendDirection
) -> None:
    state = TrendLifecycleState("ABCUSDT", generation=1)
    for _ in range(3):
        state = advance_lifecycle(state, TrendEvidence(direction, 80, 1), policy)
    expected = (
        TrendPhase.CONFIRMED_UP if direction is TrendDirection.UP else TrendPhase.CONFIRMED_DOWN
    )
    assert state.phase is expected
