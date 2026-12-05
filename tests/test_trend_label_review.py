from __future__ import annotations

import json
from pathlib import Path

import pytest

from top_futures_notification_bot.trend_label_review import (
    LabelGate,
    evaluate_consensus,
    evaluate_review,
    write_review_decision,
)


def packet(count: int = 10) -> dict[str, object]:
    return {"samples": [{"sample_id": f"S{index}"} for index in range(count)]}


def labels(values: list[str], reviewer: str) -> list[dict[str, str]]:
    return [
        {"sample_id": f"S{index}", "label": value, "reviewer": reviewer}
        for index, value in enumerate(values)
    ]


def test_review_computes_multiclass_kappa_and_disagreements() -> None:
    values_a = ["UP", "DOWN", "NO_TREND", "CHOP", "UP"]
    values_b = ["UP", "DOWN", "NO_TREND", "NO_TREND", "UP"]
    result = evaluate_review(packet(5), labels(values_a, "A"), labels(values_b, "B"))
    assert result.raw_agreement == 0.8
    assert result.disagreements == ("S3",)
    assert 0 < result.cohen_kappa < 1


def test_review_requires_exact_blind_coverage_and_reviewer_identity() -> None:
    with pytest.raises(ValueError, match="cover"):
        evaluate_review(packet(2), labels(["UP"], "A"), labels(["UP", "DOWN"], "B"))
    with pytest.raises(ValueError, match="identity"):
        evaluate_review(packet(1), labels(["UP"], "B"), labels(["UP"], "B"))


def test_consensus_minimum_gate_fails_closed() -> None:
    values = ["NO_TREND"] * 10
    result = evaluate_consensus(packet(10), labels(values, "ADJUDICATED"))
    assert not result.passed
    assert result.shortages["UP"] == 40
    assert result.shortages["NO_TREND"] == 70


def test_decision_blocks_threshold_and_keeps_holdout_sealed(tmp_path: Path) -> None:
    agreement = evaluate_review(
        packet(5),
        labels(["UP", "DOWN", "NO_TREND", "CHOP", "UP"], "A"),
        labels(["UP", "DOWN", "NO_TREND", "CHOP", "UP"], "B"),
    )
    gate = LabelGate(False, {"UP": 2}, {"UP": 38})
    output = write_review_decision(
        agreement=agreement, gate=gate, output=tmp_path / "report.json"
    )
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["dual_review"]["passed"] is True
    assert payload["threshold_selection"]["status"] == "BLOCKED"
    assert payload["threshold_selection"]["threshold"] is None
    assert payload["holdout_audit"]["status"] == "NOT_RUN"
    assert payload["production_decision"] == "NO_GO"
