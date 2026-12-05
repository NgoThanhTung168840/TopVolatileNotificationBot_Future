from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from top_futures_notification_bot.config import ConfigurationError, Settings
from top_futures_notification_bot.telegram import DeliveryResult
from top_futures_notification_bot.trend_alerting import commit_trend_delivery
from top_futures_notification_bot.trend_features import TrendDirection
from top_futures_notification_bot.trend_production import trend_artifact_sha256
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
    open_time = time * 60_000
    return TrendCandidate(
        symbol,
        TrendDirection.UP,
        open_time + 60_999,
        generation,
        score,
        HASH,
        open_time,
        open_time + 59_999,
        ready,
    )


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


@pytest.mark.parametrize("direction", [TrendDirection.UP, TrendDirection.DOWN])
def test_acceleration_requires_exact_consecutive_count_and_resets(
    policy: TrendLifecyclePolicy, direction: TrendDirection
) -> None:
    confirmed = (
        TrendPhase.CONFIRMED_UP if direction is TrendDirection.UP else TrendPhase.CONFIRMED_DOWN
    )
    state = TrendLifecycleState("ABCUSDT", confirmed, direction, evidence_count=3, generation=1)
    strong = TrendEvidence(direction, 95, 1)
    state = advance_lifecycle(state, strong, policy)
    assert state.phase is confirmed and state.acceleration_count == 1
    state = advance_lifecycle(state, TrendEvidence(direction, 80, 1), policy)
    assert state.phase is confirmed and state.acceleration_count == 0
    state = advance_lifecycle(state, strong, policy)
    assert state.phase is confirmed and state.acceleration_count == 1
    state = advance_lifecycle(state, strong, policy)
    assert state.phase is TrendPhase.ACCELERATING


@pytest.mark.parametrize(
    "field,value",
    [
        ("evaluation_time_ms", True),
        ("generation", False),
        ("policy_hash", "z" * 64),
    ],
)
def test_candidate_rejects_non_strict_identity(field: str, value: object) -> None:
    valid = candidate("ABCUSDT", 80, 1)
    with pytest.raises(ValueError, match="invalid trend candidate"):
        replace(valid, **{field: value})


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


@pytest.mark.parametrize(
    "result",
    [
        DeliveryResult(False, 0, 1, 1, False, "HTTP_500"),
        DeliveryResult(False, 0, 1, 1, True, "TIMEOUT"),
    ],
)
def test_confirmation_failure_or_ambiguous_does_not_commit(result: DeliveryResult) -> None:
    store = TrendStateStore()
    expected = store.get("ABCUSDT", 1)
    projected = replace(
        expected, phase=TrendPhase.CONFIRMED_UP, direction=TrendDirection.UP, version=1
    )
    assert not commit_trend_delivery(result, state=store, expected=expected, projected=projected)
    assert store.get("ABCUSDT", 1) == expected


def test_confirmation_success_commits_state_and_delivery() -> None:
    store = TrendStateStore()
    expected = store.get("ABCUSDT", 1)
    projected = replace(
        expected, phase=TrendPhase.CONFIRMED_UP, direction=TrendDirection.UP, version=1
    )
    assert commit_trend_delivery(
        DeliveryResult(True, 1, 1), state=store, expected=expected, projected=projected
    )
    state = store.get("ABCUSDT", 1)
    assert state.phase is TrendPhase.CONFIRMED_UP and state.alert_sent


@pytest.mark.parametrize(
    "mutation",
    [
        {"generation": 2},
        {"version": 7},
        {"direction": TrendDirection.DOWN},
    ],
)
def test_confirmation_rejects_invalid_projection(mutation: dict[str, object]) -> None:
    store = TrendStateStore()
    expected = store.get("ABCUSDT", 1)
    projected = replace(
        expected, phase=TrendPhase.CONFIRMED_UP, direction=TrendDirection.UP, version=1
    )
    projected = replace(projected, **mutation)
    assert not commit_trend_delivery(
        DeliveryResult(True, 1, 1), state=store, expected=expected, projected=projected
    )
    assert store.get("ABCUSDT", 1) == expected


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


def _write_policy(path: Path, decision: str = "GO") -> str:
    path.write_text(
        json.dumps(
            {
                "schema_version": "trend-production-policy-v1",
                "production_decision": decision,
                "approval_basis": "owner-acceptance-baseline-v2",
                "lifecycle": {
                    "score_threshold": 70,
                    "acceleration_threshold": 90,
                    "weakening_threshold": 50,
                    "confirmation_evaluations": 3,
                    "acceleration_evaluations": 2,
                    "weakening_evaluations": 2,
                    "ending_evaluations": 4,
                    "rearm_evaluations": 2,
                },
                "detector": {
                    "return_vol_strength": 3.0,
                    "directional_efficiency": 0.55,
                    "progressive_close_ratio": 0.6,
                    "regression_fit": 0.65,
                    "structure": 0.55,
                    "max_pullback_ratio": 0.8,
                    "max_single_candle_contribution": 1.2,
                    "max_spread_bps": 5.0,
                    "max_last_mark_bps": 20.0,
                    "max_execution_age_ms": 5000,
                    "min_top_book_notional": 0.0,
                },
            }
        ),
        encoding="utf-8",
    )
    return trend_artifact_sha256(json.loads(path.read_text(encoding="utf-8")))


def test_trend_config_defaults_off_and_production_requires_artifact(tmp_path: Path) -> None:
    settings = Settings.from_env({})
    assert not settings.trend_alert_enabled and not settings.trend_shadow_enabled
    with pytest.raises(ConfigurationError, match="frozen T2"):
        Settings.from_env({"TREND_ALERT_ENABLED": "true"})
    artifact = tmp_path / "policy.json"
    digest = _write_policy(artifact)
    enabled = Settings.from_env(
        {
            "TREND_ALERT_ENABLED": "true",
            "TREND_CALIBRATION_ARTIFACT_PATH": str(artifact),
            "TREND_CALIBRATION_ARTIFACT_SHA256": digest,
        }
    )
    assert enabled.trend_alert_enabled
    with pytest.raises(ConfigurationError, match="hash mismatch"):
        Settings.from_env(
            {
                "TREND_ALERT_ENABLED": "true",
                "TREND_CALIBRATION_ARTIFACT_PATH": str(artifact),
                "TREND_CALIBRATION_ARTIFACT_SHA256": "b" * 64,
            }
        )
    no_go = tmp_path / "no-go.json"
    no_go_digest = _write_policy(no_go, "NO_GO")
    with pytest.raises(ConfigurationError, match="not production-approved"):
        Settings.from_env(
            {
                "TREND_ALERT_ENABLED": "true",
                "TREND_CALIBRATION_ARTIFACT_PATH": str(no_go),
                "TREND_CALIBRATION_ARTIFACT_SHA256": no_go_digest,
            }
        )
    invalid = json.loads(artifact.read_text(encoding="utf-8"))
    invalid["lifecycle"]["confirmation_evaluations"] = 2.5
    artifact.write_text(json.dumps(invalid), encoding="utf-8")
    invalid_digest = trend_artifact_sha256(invalid)
    with pytest.raises(ConfigurationError, match="invalid policy values"):
        Settings.from_env(
            {
                "TREND_ALERT_ENABLED": "true",
                "TREND_CALIBRATION_ARTIFACT_PATH": str(artifact),
                "TREND_CALIBRATION_ARTIFACT_SHA256": invalid_digest,
            }
        )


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
