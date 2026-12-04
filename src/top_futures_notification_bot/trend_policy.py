"""Load and authenticate a frozen, production-approved T2 policy artifact."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ApprovedTrendPolicy:
    artifact_sha256: str
    score_threshold: float
    acceleration_threshold: float
    weakening_threshold: float
    confirmation_evaluations: int
    acceleration_evaluations: int
    weakening_evaluations: int
    ending_evaluations: int
    rearm_evaluations: int


def load_approved_trend_policy(path: str, expected_sha256: str) -> ApprovedTrendPolicy:
    try:
        payload = Path(path).read_bytes()
    except OSError as exc:
        raise ValueError("trend policy artifact is unavailable") from exc
    actual = hashlib.sha256(payload).hexdigest()
    if actual.lower() != expected_sha256.lower():
        raise ValueError("trend policy artifact hash mismatch")
    try:
        document: Any = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("trend policy artifact is not valid JSON") from exc
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != 1
        or document.get("production_decision") != "GO"
    ):
        raise ValueError("trend policy artifact is not production-approved")
    lifecycle = document.get("lifecycle")
    if not isinstance(lifecycle, dict):
        raise ValueError("trend policy artifact lacks lifecycle contract")
    float_fields = ("score_threshold", "acceleration_threshold", "weakening_threshold")
    count_fields = (
        "confirmation_evaluations",
        "acceleration_evaluations",
        "weakening_evaluations",
        "ending_evaluations",
        "rearm_evaluations",
    )
    if set(lifecycle) != set(float_fields) | set(count_fields):
        raise ValueError("trend policy artifact has invalid lifecycle fields")
    if any(
        isinstance(lifecycle[name], bool) or not isinstance(lifecycle[name], (int, float))
        for name in float_fields
    ):
        raise ValueError("trend policy artifact has invalid lifecycle values")
    if any(
        isinstance(lifecycle[name], bool) or not isinstance(lifecycle[name], int)
        for name in count_fields
    ):
        raise ValueError("trend policy artifact has invalid lifecycle values")
    floats = {name: float(lifecycle[name]) for name in float_fields}
    counts = {name: lifecycle[name] for name in count_fields}
    from .trend_state import TrendLifecyclePolicy

    policy = TrendLifecyclePolicy(
        confirmation_evaluations=counts["confirmation_evaluations"],
        acceleration_evaluations=counts["acceleration_evaluations"],
        weakening_evaluations=counts["weakening_evaluations"],
        ending_evaluations=counts["ending_evaluations"],
        rearm_evaluations=counts["rearm_evaluations"],
        score_threshold=floats["score_threshold"],
        acceleration_threshold=floats["acceleration_threshold"],
        weakening_threshold=floats["weakening_threshold"],
    )
    policy.validate()
    return ApprovedTrendPolicy(
        actual,
        policy.score_threshold,
        policy.acceleration_threshold,
        policy.weakening_threshold,
        policy.confirmation_evaluations,
        policy.acceleration_evaluations,
        policy.weakening_evaluations,
        policy.ending_evaluations,
        policy.rearm_evaluations,
    )
