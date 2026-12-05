"""Dual-review agreement and prerequisite gates for T2 threshold selection."""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LABELS = ("UP", "DOWN", "NO_TREND", "SPIKE_REVERSAL", "CHOP", "INSUFFICIENT")
MINIMUM_CLASS_COUNTS: Mapping[str, int] = {
    "UP": 40,
    "DOWN": 40,
    "SPIKE_REVERSAL": 40,
    "CHOP": 40,
    "NO_TREND": 80,
    "INSUFFICIENT": 20,
}


@dataclass(frozen=True, slots=True)
class ReviewAgreement:
    sample_count: int
    agreements: int
    raw_agreement: float
    cohen_kappa: float
    disagreements: tuple[str, ...]
    counts_a: Mapping[str, int]
    counts_b: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class LabelGate:
    passed: bool
    counts: Mapping[str, int]
    shortages: Mapping[str, int]


def evaluate_review(
    packet: Mapping[str, Any],
    reviewer_a: Sequence[Mapping[str, Any]],
    reviewer_b: Sequence[Mapping[str, Any]],
) -> ReviewAgreement:
    samples = packet.get("samples")
    if not isinstance(samples, list):
        raise ValueError("packet samples must be an array")
    packet_ids = [strict_string(item.get("sample_id"), "packet sample ID") for item in samples]
    if len(packet_ids) != len(set(packet_ids)):
        raise ValueError("packet sample IDs must be unique")
    labels_a = validate_labels(reviewer_a, expected_ids=packet_ids, expected_reviewer="A")
    labels_b = validate_labels(reviewer_b, expected_ids=packet_ids, expected_reviewer="B")
    agreements = sum(labels_a[item] == labels_b[item] for item in packet_ids)
    counts_a = Counter(labels_a.values())
    counts_b = Counter(labels_b.values())
    total = len(packet_ids)
    observed = agreements / total if total else 0.0
    expected = (
        sum(counts_a[label] * counts_b[label] for label in LABELS) / (total * total)
        if total
        else 0.0
    )
    kappa = (observed - expected) / (1.0 - expected) if expected < 1.0 else 1.0
    if not math.isfinite(kappa):
        raise ValueError("Cohen kappa is not finite")
    return ReviewAgreement(
        total,
        agreements,
        observed,
        kappa,
        tuple(item for item in packet_ids if labels_a[item] != labels_b[item]),
        dict(counts_a),
        dict(counts_b),
    )


def evaluate_consensus(
    packet: Mapping[str, Any], consensus: Sequence[Mapping[str, Any]]
) -> LabelGate:
    samples = packet.get("samples")
    if not isinstance(samples, list):
        raise ValueError("packet samples must be an array")
    packet_ids = [strict_string(item.get("sample_id"), "packet sample ID") for item in samples]
    labels = validate_labels(consensus, expected_ids=packet_ids, expected_reviewer=None)
    counts = Counter(labels.values())
    shortages = {
        label: required - counts[label]
        for label, required in MINIMUM_CLASS_COUNTS.items()
        if counts[label] < required
    }
    return LabelGate(not shortages, dict(counts), shortages)


def write_review_decision(
    *,
    agreement: ReviewAgreement,
    gate: LabelGate,
    output: Path,
    kappa_floor: float = 0.70,
) -> Path:
    if not 0 <= kappa_floor <= 1:
        raise ValueError("kappa floor must be within [0, 1]")
    kappa_pass = agreement.cohen_kappa >= kappa_floor
    labels_ready = kappa_pass and gate.passed
    payload = {
        "schema_version": "trend-t2-label-review-v1",
        "dual_review": {
            "sample_count": agreement.sample_count,
            "agreements": agreement.agreements,
            "raw_agreement": agreement.raw_agreement,
            "cohen_kappa": agreement.cohen_kappa,
            "kappa_floor": kappa_floor,
            "passed": kappa_pass,
            "disagreements": list(agreement.disagreements),
            "counts_a": dict(agreement.counts_a),
            "counts_b": dict(agreement.counts_b),
        },
        "consensus": {
            "counts": dict(gate.counts),
            "minimum_required": dict(MINIMUM_CLASS_COUNTS),
            "shortages": dict(gate.shortages),
            "passed": gate.passed,
        },
        "threshold_selection": {
            "status": "BLOCKED" if not labels_ready else "READY",
            "threshold": None,
            "reason": (
                "KAPPA_BELOW_0_70"
                if not kappa_pass
                else "INSUFFICIENT_PER_CLASS_LABELS"
                if not gate.passed
                else "PREREQUISITES_MET"
            ),
        },
        "holdout_audit": {
            "status": "NOT_RUN",
            "reason": "NO_FROZEN_VALIDATION_THRESHOLD",
            "metrics": None,
        },
        "production_decision": "NO_GO",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(canonical_json(payload) + "\n", encoding="utf-8")
    return output


def validate_labels(
    rows: Sequence[Mapping[str, Any]],
    *,
    expected_ids: Sequence[str],
    expected_reviewer: str | None,
) -> Mapping[str, str]:
    mapped: dict[str, str] = {}
    for row in rows:
        sample_id = strict_string(row.get("sample_id"), "label sample ID")
        label = strict_string(row.get("label"), "label")
        if label not in LABELS:
            raise ValueError(f"unsupported label: {label}")
        reviewer = strict_string(row.get("reviewer"), "reviewer")
        if expected_reviewer is not None and reviewer != expected_reviewer:
            raise ValueError("reviewer identity mismatch")
        if sample_id in mapped:
            raise ValueError("duplicate label sample ID")
        mapped[sample_id] = label
    if set(mapped) != set(expected_ids):
        raise ValueError("labels must cover the blind packet exactly")
    return mapped


def load_object(path: Path) -> Mapping[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain an object")
    return payload


def load_array(path: Path) -> Sequence[Mapping[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
        raise ValueError(f"{path.name} must contain an array of objects")
    return payload


def strict_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

