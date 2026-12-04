from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from top_futures_notification_bot.trend_t5_evidence import evaluate_gates, summarize_shadow

SHA40 = "a" * 40
SHA64 = "b" * 64
ROOT = Path(__file__).resolve().parents[1]


def observation(**extra: object) -> dict[str, object]:
    return {
        "status": "PASS",
        "artifact_sha256": SHA64,
        "reviewer": "reviewer",
        "notes": "reviewed",
        **extra,
    }


def segment(identity: str, start: str, end: str) -> dict[str, object]:
    return {
        "segment_id": identity,
        "started_at_utc": start,
        "ended_at_utc": end,
        "symbol_count": 20,
        "candidates": 40,
        "confirmed": 10,
        "vetoed": 30,
        "periodic_differences": 0,
        "dropped_frames": 0,
        "latency_p95_ms": 25.0,
        "live_wall_clock": True,
    }


def dependencies() -> dict[str, object]:
    return {
        "t2": {
            "schema_version": "trend-t2-production-artifact-v1",
            "production_decision": "GO",
            "verified": True,
            "serialized_scorer_sha256": SHA64,
            "has_frozen_cdf": True,
            "has_bucket_boundaries": True,
            "has_veto_execution_policy": True,
        },
        "t4": {
            "schema_version": "trend-t4-production-readiness-v1",
            "production_decision": "GO",
            "verified": True,
            "commit_sha": SHA40,
            "config_fingerprint": SHA64,
            "serialized_scorer_sha256": SHA64,
            "websocket_composed": True,
            "periodic_shared_arbiter": True,
        },
    }


def passing_inputs() -> dict[str, Any]:
    drills = [
        "WS_DISCONNECT",
        "WS_STALE",
        "WS_ROTATION",
        "REST_TIMEOUT",
        "REST_429",
        "REST_418",
        "TG_TIMEOUT",
        "TG_429",
        "TG_AMBIGUOUS",
        "RESTART_FORMING",
        "RESTART_CONFIRMED",
        "RESTART_WEAKENING",
        "TOKEN_ROTATION",
        "EMERGENCY_DISABLE",
    ]
    return {
        "commit_sha": SHA40,
        "config_fingerprint": SHA64,
        "repository": observation(production_disabled=True),
        "dependencies": dependencies(),
        "shadow": observation(
            segments=[segment("shadow", "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")]
        ),
        "reconciliation": observation(
            live_reviewed=30,
            up_count=10,
            down_count=10,
            rejected_spike_or_chop=10,
            discrepancies=0,
            dual_reviewed=30,
        ),
        "telegram": observation(
            explicit_approval=True,
            test_chat_only=True,
            escaping_passed=True,
            length_passed=True,
            timestamp_passed=True,
            rate_retry_passed=True,
            ambiguous_no_commit_passed=True,
            success_commit_passed=True,
            no_secrets_recorded=True,
        ),
        "fault": observation(
            passed_drills=drills,
            periodic_differences=0,
            rollback_verified=True,
            no_orphan_tasks=True,
        ),
        "pilot": observation(
            segments=[segment("pilot", "2026-12-02T00:00:00Z", "2026-12-05T00:00:00Z")],
            reviewed_alerts=30,
            duplicates=0,
            delivery_failures=0,
            slo_breaches=0,
            resource_isolation_failures=0,
            threshold_drift_percent=0,
            approved_thresholds={
                "approved": True,
                "artifact_sha256": SHA64,
                "precision_min": 0.70,
                "false_positive_rate_max": 0.30,
                "missed_trend_rate_max": 0.25,
                "bucket_drift_rate_max": 0.10,
                "alerts_per_day_max": 20,
            },
            acceptance_metrics={
                "true_positive": 24,
                "false_positive": 6,
                "missed_trends": 6,
                "reviewed_alerts": 30,
                "reviewed_trend_opportunities": 30,
                "alert_count": 30,
            },
            bucket_drift=[
                {
                    "liquidity_bucket": "LIQUID",
                    "volatility_bucket": "HIGH",
                    "sample_count": 10,
                    "drift_rate": 0.05,
                },
                {
                    "liquidity_bucket": "THIN",
                    "volatility_bucket": "NORMAL",
                    "sample_count": 10,
                    "drift_rate": 0.08,
                },
            ],
        ),
        "owner": observation(written_approval=True),
    }


def test_complete_typed_evidence_can_pass() -> None:
    result = evaluate_gates(**passing_inputs())
    assert result["production_decision"] == "GO"
    assert [gate["id"] for gate in result["gates"]] == [
        "G1_REPOSITORY",
        "G2_SHADOW_6H",
        "G3_LIVE_RECONCILIATION",
        "G4_TELEGRAM_CANARY",
        "G5_FAULT_ROLLBACK",
        "G6_PILOT_3_7D",
        "G7_OWNER_APPROVAL",
    ]


@pytest.mark.parametrize(
    ("dependency", "field", "value"),
    [
        ("t2", "production_decision", "NO_GO"),
        ("t2", "serialized_scorer_sha256", None),
        ("t2", "has_frozen_cdf", False),
        ("t4", "production_decision", "NO_GO"),
        ("t4", "commit_sha", "c" * 40),
        ("t4", "config_fingerprint", "c" * 64),
        ("t4", "serialized_scorer_sha256", "c" * 64),
        ("t4", "websocket_composed", False),
    ],
)
def test_dependency_mismatch_blocks_g1(dependency: str, field: str, value: object) -> None:
    inputs = passing_inputs()
    inputs["dependencies"][dependency][field] = value
    result = evaluate_gates(**inputs)
    assert result["production_decision"] == "NO_GO"
    assert result["gates"][0]["status"] == "BLOCKED"


def test_current_t2_artifact_cannot_produce_go() -> None:
    current = json.loads((ROOT / "docs/evidence/trend-t2-calibration-status.json").read_text())
    inputs = passing_inputs()
    inputs["dependencies"]["t2"] = current
    assert evaluate_gates(**inputs)["production_decision"] == "NO_GO"


@pytest.mark.parametrize(
    "segments",
    [
        [
            segment("a", "2026-12-01T00:00:00Z", "2026-12-01T12:00:00Z"),
            segment("b", "2026-12-01T13:00:00Z", "2026-12-02T01:00:00Z"),
        ],
        [
            segment("a", "2026-12-01T00:00:00Z", "2026-12-01T13:00:00Z"),
            segment("b", "2026-12-01T12:00:00Z", "2026-12-02T00:00:00Z"),
        ],
        [
            segment("same", "2026-12-01T00:00:00Z", "2026-12-01T12:00:00Z"),
            segment("same", "2026-12-01T12:00:00Z", "2026-12-02T00:00:00Z"),
        ],
    ],
)
def test_shadow_rejects_gap_overlap_and_duplicate_identity(
    segments: list[dict[str, object]],
) -> None:
    with pytest.raises(ValueError, match=r"continuous|unique"):
        summarize_shadow(segments)


def test_shadow_accepts_exact_continuous_6h_boundary() -> None:
    inputs = passing_inputs()
    inputs["shadow"]["segments"] = [
        segment("a", "2026-12-01T00:00:00Z", "2026-12-01T03:00:00Z"),
        segment("b", "2026-12-01T03:00:00Z", "2026-12-01T06:00:00Z"),
    ]
    assert evaluate_gates(**inputs)["gates"][1]["status"] == "PASS"


def test_shadow_rejects_below_six_hour_boundary() -> None:
    inputs = passing_inputs()
    inputs["shadow"]["segments"] = [
        segment("short", "2026-12-01T00:00:00Z", "2026-12-01T05:59:59Z")
    ]
    assert evaluate_gates(**inputs)["gates"][1]["status"] == "FAIL"


def test_shadow_symbol_coverage_uses_minimum_across_every_segment() -> None:
    inputs = passing_inputs()
    low = segment("b", "2026-12-01T12:00:00Z", "2026-12-02T00:00:00Z")
    low["symbol_count"] = 19
    inputs["shadow"]["segments"] = [
        segment("a", "2026-12-01T00:00:00Z", "2026-12-01T12:00:00Z"),
        low,
    ]
    result = evaluate_gates(**inputs)
    assert result["gates"][1]["status"] == "FAIL"


@pytest.mark.parametrize(
    ("section", "field", "value", "gate"),
    [
        ("telegram", "ambiguous_no_commit_passed", False, 3),
        ("telegram", "test_chat_only", False, 3),
        ("fault", "rollback_verified", False, 4),
        ("fault", "periodic_differences", 1, 4),
        ("pilot", "duplicates", 1, 5),
        ("pilot", "slo_breaches", 1, 5),
        ("pilot", "threshold_drift_percent", 0.01, 5),
        ("pilot", "reviewed_alerts", 29, 5),
    ],
)
def test_typed_canary_fault_and_pilot_fail_closed(
    section: str, field: str, value: object, gate: int
) -> None:
    inputs = passing_inputs()
    inputs[section][field] = value
    result = evaluate_gates(**inputs)
    assert result["production_decision"] == "NO_GO"
    assert result["gates"][gate]["status"] != "PASS"


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("approved_thresholds", "approved", False),
        ("approved_thresholds", "precision_min", 0.90),
        ("approved_thresholds", "false_positive_rate_max", 0.10),
        ("approved_thresholds", "missed_trend_rate_max", 0.10),
        ("approved_thresholds", "alerts_per_day_max", 9),
        ("acceptance_metrics", "reviewed_alerts", 29),
        ("acceptance_metrics", "missed_trends", 20),
    ],
)
def test_pilot_acceptance_targets_are_fail_closed(section: str, field: str, value: object) -> None:
    inputs = passing_inputs()
    inputs["pilot"][section][field] = value
    result = evaluate_gates(**inputs)
    assert result["production_decision"] == "NO_GO"
    assert result["gates"][5]["status"] == "BLOCKED"


def test_pilot_bucket_sample_and_drift_boundaries() -> None:
    inputs = passing_inputs()
    first = inputs["pilot"]["bucket_drift"][0]
    first["sample_count"] = 9
    assert evaluate_gates(**inputs)["gates"][5]["status"] == "BLOCKED"


def test_pilot_opportunity_identity_must_match_true_positive_plus_missed() -> None:
    inputs = passing_inputs()
    inputs["pilot"]["acceptance_metrics"]["reviewed_trend_opportunities"] = 31
    result = evaluate_gates(**inputs)
    assert result["production_decision"] == "NO_GO"
    assert result["gates"][5]["status"] == "BLOCKED"
    inputs = passing_inputs()
    inputs["pilot"]["bucket_drift"][0]["drift_rate"] = 0.100001
    assert evaluate_gates(**inputs)["gates"][5]["status"] == "BLOCKED"


def test_missing_live_evidence_remains_not_run_or_blocked() -> None:
    inputs = passing_inputs()
    for key in ("shadow", "reconciliation", "telegram", "fault", "pilot", "owner"):
        inputs[key] = None
    result = evaluate_gates(**inputs)
    assert [gate["status"] for gate in result["gates"]] == [
        "PASS",
        "NOT_RUN",
        "NOT_RUN",
        "BLOCKED",
        "NOT_RUN",
        "BLOCKED",
        "BLOCKED",
    ]
