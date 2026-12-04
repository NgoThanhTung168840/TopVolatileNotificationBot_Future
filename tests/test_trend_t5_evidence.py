from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from top_futures_notification_bot.trend_t5_evidence import (
    ShadowSummary,
    evaluate_gates,
    summarize_shadow,
)

SHA40 = "a" * 40
SHA64 = "b" * 64


def observation(**extra: object) -> dict[str, object]:
    return {
        "status": "PASS",
        "artifact_sha256": SHA64,
        "reviewer": "reviewer@example.invalid",
        "notes": "reviewed",
        **extra,
    }


def passing_inputs() -> dict[str, Any]:
    return {
        "commit_sha": SHA40,
        "config_fingerprint": SHA64,
        "repository": observation(production_disabled=True),
        "shadow": observation(
            started_at_utc="2026-12-01T00:00:00Z",
            ended_at_utc="2026-12-02T00:00:01Z",
            symbol_count=20,
            candidates=40,
            confirmed=10,
            vetoed=30,
            periodic_differences=0,
            dropped_frames=0,
            latency_p95_ms=25.0,
            live_wall_clock=True,
        ),
        "reconciliation": observation(
            live_reviewed=30,
            up_count=10,
            down_count=10,
            rejected_spike_or_chop=10,
            discrepancies=0,
            dual_reviewed=30,
        ),
        "telegram": observation(),
        "fault": observation(),
        "pilot": observation(live_duration_days=3, live_wall_clock=True),
        "owner": observation(written_approval=True),
    }


def test_all_gates_require_real_minimums_and_approval() -> None:
    result = evaluate_gates(**passing_inputs())
    assert result["production_decision"] == "GO"
    assert [gate["status"] for gate in result["gates"]] == ["PASS"] * 7


@pytest.mark.parametrize(
    ("section", "field", "value", "gate"),
    [
        ("repository", "production_disabled", False, 0),
        ("shadow", "live_wall_clock", False, 1),
        ("shadow", "symbol_count", 19, 1),
        ("shadow", "periodic_differences", 1, 1),
        ("reconciliation", "live_reviewed", 29, 2),
        ("reconciliation", "down_count", 0, 2),
        ("reconciliation", "discrepancies", 1, 2),
        ("pilot", "live_duration_days", 2.99, 5),
        ("owner", "written_approval", False, 6),
    ],
)
def test_any_missing_minimum_is_no_go(section: str, field: str, value: object, gate: int) -> None:
    inputs = passing_inputs()
    inputs[section][field] = value
    if section == "reconciliation" and field == "live_reviewed":
        inputs[section]["dual_reviewed"] = value
    result = evaluate_gates(**inputs)
    assert result["production_decision"] == "NO_GO"
    assert result["gates"][gate]["status"] != "PASS"


def test_missing_live_inputs_remain_not_run_or_blocked() -> None:
    inputs = passing_inputs()
    for key in ("shadow", "reconciliation", "telegram", "fault", "pilot", "owner"):
        inputs[key] = None
    result = evaluate_gates(**inputs)
    assert result["production_decision"] == "NO_GO"
    assert [gate["status"] for gate in result["gates"]] == [
        "PASS",
        "NOT_RUN",
        "NOT_RUN",
        "BLOCKED",
        "NOT_RUN",
        "BLOCKED",
        "BLOCKED",
    ]


def test_pass_requires_reviewer_and_checksum() -> None:
    inputs = passing_inputs()
    inputs["fault"] = observation(reviewer=None)
    with pytest.raises(ValueError, match="PASS requires"):
        evaluate_gates(**inputs)


def test_shadow_rejects_fake_clock_and_non_finite_metrics() -> None:
    row = deepcopy(passing_inputs()["shadow"])
    row["latency_p95_ms"] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        ShadowSummary.from_mapping(row)
    row["latency_p95_ms"] = 2
    row["live_wall_clock"] = 1
    with pytest.raises(ValueError, match="boolean"):
        ShadowSummary.from_mapping(row)


def test_summarizer_keeps_only_aggregate_fields() -> None:
    row = passing_inputs()["shadow"]
    summary = summarize_shadow([row, row])
    assert summary["candidates"] == 80
    assert summary["symbol_count"] == 20
    assert "symbol" not in summary
    assert "candles" not in summary


def test_prerequisite_failure_blocks_pilot_and_owner_even_if_marked_pass() -> None:
    inputs = passing_inputs()
    inputs["fault"] = observation(status="FAIL")
    result = evaluate_gates(**inputs)
    assert result["gates"][5]["status"] == "BLOCKED"
    assert result["gates"][6]["status"] == "BLOCKED"


@pytest.mark.parametrize("bad", [True, 1.5, -1])
def test_counts_are_strict_non_negative_integers(bad: object) -> None:
    row = deepcopy(passing_inputs()["shadow"])
    row["candidates"] = bad
    with pytest.raises(ValueError, match="candidates"):
        ShadowSummary.from_mapping(row)
