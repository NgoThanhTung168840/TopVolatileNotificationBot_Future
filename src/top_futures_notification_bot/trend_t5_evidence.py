"""Fail-closed T5 evidence aggregation and release decision helpers.

This module deliberately does not collect market payloads or invoke Telegram.  It
turns operator-supplied aggregate observations into a deterministic evidence
document; elapsed-time and approval gates cannot be satisfied by fixtures.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, TypedDict

SCHEMA_VERSION = "trend-t5-evidence-v1"
STATUSES = frozenset({"NOT_RUN", "RUNNING", "PASS", "FAIL", "BLOCKED"})
GATE_IDS = (
    "G1_REPOSITORY",
    "G2_SHADOW_24H",
    "G3_LIVE_RECONCILIATION",
    "G4_TELEGRAM_CANARY",
    "G5_FAULT_ROLLBACK",
    "G6_PILOT_3_7D",
    "G7_OWNER_APPROVAL",
)
_SHA40 = re.compile(r"[0-9a-f]{40}")
_SHA64 = re.compile(r"[0-9a-f]{64}")


class GateResult(TypedDict):
    id: str
    status: str
    artifact_sha256: str | None
    reviewer: str | None
    notes: str


class EvidenceDocument(TypedDict):
    schema_version: str
    commit_sha: str
    config_fingerprint: str
    production_decision: str
    gates: list[GateResult]


def _strict_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{name} must be finite and non-negative")
    return result


@dataclass(frozen=True, slots=True)
class ShadowSummary:
    started_at_utc: datetime
    ended_at_utc: datetime
    symbol_count: int
    candidates: int
    confirmed: int
    vetoed: int
    periodic_differences: int
    dropped_frames: int
    latency_p95_ms: float
    live_wall_clock: bool

    @classmethod
    def from_mapping(cls, row: Mapping[str, object]) -> ShadowSummary:
        started = _utc(row.get("started_at_utc"), "started_at_utc")
        ended = _utc(row.get("ended_at_utc"), "ended_at_utc")
        if ended <= started:
            raise ValueError("shadow end must be after start")
        live = row.get("live_wall_clock")
        if not isinstance(live, bool):
            raise ValueError("live_wall_clock must be boolean")
        return cls(
            started,
            ended,
            _strict_int(row.get("symbol_count"), "symbol_count"),
            _strict_int(row.get("candidates"), "candidates"),
            _strict_int(row.get("confirmed"), "confirmed"),
            _strict_int(row.get("vetoed"), "vetoed"),
            _strict_int(row.get("periodic_differences"), "periodic_differences"),
            _strict_int(row.get("dropped_frames"), "dropped_frames"),
            _finite(row.get("latency_p95_ms"), "latency_p95_ms"),
            live,
        )

    @property
    def duration_hours(self) -> float:
        return (self.ended_at_utc - self.started_at_utc).total_seconds() / 3600


@dataclass(frozen=True, slots=True)
class ReconciliationSummary:
    live_reviewed: int
    up_count: int
    down_count: int
    rejected_spike_or_chop: int
    discrepancies: int
    dual_reviewed: int

    @classmethod
    def from_mapping(cls, row: Mapping[str, object]) -> ReconciliationSummary:
        values = {
            key: _strict_int(row.get(key), key)
            for key in (
                "live_reviewed",
                "up_count",
                "down_count",
                "rejected_spike_or_chop",
                "discrepancies",
                "dual_reviewed",
            )
        }
        if values["up_count"] + values["down_count"] > values["live_reviewed"]:
            raise ValueError("direction counts exceed live reviewed count")
        if values["dual_reviewed"] > values["live_reviewed"]:
            raise ValueError("dual reviewed count exceeds live reviewed count")
        return cls(**values)


@dataclass(frozen=True, slots=True)
class GateObservation:
    status: str
    artifact_sha256: str | None
    reviewer: str | None
    notes: str

    @classmethod
    def from_mapping(cls, row: Mapping[str, object]) -> GateObservation:
        status = row.get("status")
        digest = row.get("artifact_sha256")
        reviewer = row.get("reviewer")
        notes = row.get("notes")
        if status not in STATUSES:
            raise ValueError("invalid evidence status")
        if digest is not None and (not isinstance(digest, str) or not _SHA64.fullmatch(digest)):
            raise ValueError("artifact_sha256 must be a lowercase SHA-256")
        if reviewer is not None and (not isinstance(reviewer, str) or not reviewer.strip()):
            raise ValueError("reviewer must be non-empty")
        if not isinstance(notes, str):
            raise ValueError("notes must be a string")
        if status == "PASS" and (digest is None or reviewer is None):
            raise ValueError("PASS requires artifact checksum and reviewer")
        return cls(status, digest, reviewer, notes)


def _utc(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO UTC timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        raise ValueError(f"{name} must use UTC")
    return parsed


def canonical_sha256(value: Mapping[str, Any]) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(payload.encode("utf-8")).hexdigest()


def summarize_shadow(rows: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """Aggregate bounded counters without retaining symbol/candle payloads."""
    parsed = [ShadowSummary.from_mapping(row) for row in rows]
    if not parsed:
        raise ValueError("at least one shadow summary is required")
    return {
        "started_at_utc": min(item.started_at_utc for item in parsed).isoformat(),
        "ended_at_utc": max(item.ended_at_utc for item in parsed).isoformat(),
        "duration_hours": max(item.ended_at_utc for item in parsed).timestamp() / 3600
        - min(item.started_at_utc for item in parsed).timestamp() / 3600,
        "symbol_count": max(item.symbol_count for item in parsed),
        "candidates": sum(item.candidates for item in parsed),
        "confirmed": sum(item.confirmed for item in parsed),
        "vetoed": sum(item.vetoed for item in parsed),
        "periodic_differences": sum(item.periodic_differences for item in parsed),
        "dropped_frames": sum(item.dropped_frames for item in parsed),
        "latency_p95_ms_max": max(item.latency_p95_ms for item in parsed),
        "live_wall_clock": all(item.live_wall_clock for item in parsed),
    }


def evaluate_gates(
    *,
    commit_sha: str,
    config_fingerprint: str,
    repository: Mapping[str, object],
    shadow: Mapping[str, object] | None,
    reconciliation: Mapping[str, object] | None,
    telegram: Mapping[str, object] | None,
    fault: Mapping[str, object] | None,
    pilot: Mapping[str, object] | None,
    owner: Mapping[str, object] | None,
) -> EvidenceDocument:
    """Build the seven-gate decision; every missing prerequisite fails closed."""
    if not _SHA40.fullmatch(commit_sha):
        raise ValueError("commit_sha must be a lowercase 40-character SHA")
    if not _SHA64.fullmatch(config_fingerprint):
        raise ValueError("config_fingerprint must be a lowercase SHA-256")

    gates: list[GateResult] = []

    def add(gate_id: str, observation: GateObservation) -> None:
        gates.append(
            {
                "id": gate_id,
                "status": observation.status,
                "artifact_sha256": observation.artifact_sha256,
                "reviewer": observation.reviewer,
                "notes": observation.notes,
            }
        )

    repo = GateObservation.from_mapping(repository)
    if repo.status == "PASS" and not bool(repository.get("production_disabled")):
        repo = GateObservation(
            "FAIL", repo.artifact_sha256, repo.reviewer, "Production flags not disabled."
        )
    add(GATE_IDS[0], repo)

    if shadow is None:
        add(GATE_IDS[1], GateObservation("NOT_RUN", None, None, "No live shadow evidence."))
    else:
        shadow_summary = ShadowSummary.from_mapping(shadow)
        supplied = GateObservation.from_mapping(shadow)
        eligible = (
            supplied.status == "PASS"
            and shadow_summary.live_wall_clock
            and shadow_summary.duration_hours >= 24
            and shadow_summary.symbol_count >= 20
            and shadow_summary.periodic_differences == 0
        )
        add(
            GATE_IDS[1],
            supplied
            if eligible
            else GateObservation(
                "FAIL",
                supplied.artifact_sha256,
                supplied.reviewer,
                "Shadow minimum or periodic equivalence not met.",
            ),
        )

    if reconciliation is None:
        add(GATE_IDS[2], GateObservation("NOT_RUN", None, None, "No live reconciliation evidence."))
    else:
        reconciliation_summary = ReconciliationSummary.from_mapping(reconciliation)
        supplied = GateObservation.from_mapping(reconciliation)
        eligible = (
            supplied.status == "PASS"
            and reconciliation_summary.live_reviewed >= 30
            and reconciliation_summary.up_count > 0
            and reconciliation_summary.down_count > 0
            and reconciliation_summary.rejected_spike_or_chop > 0
            and reconciliation_summary.discrepancies == 0
            and reconciliation_summary.dual_reviewed == reconciliation_summary.live_reviewed
        )
        status = (
            supplied
            if eligible
            else GateObservation(
                "BLOCKED",
                supplied.artifact_sha256,
                supplied.reviewer,
                "Live sample minimum/distribution/review not met.",
            )
        )
        add(GATE_IDS[2], status)

    for index, raw, missing_note in (
        (3, telegram, "Test-chat token and explicit approval not supplied."),
        (4, fault, "Fault and rollback drills not run."),
    ):
        add(
            GATE_IDS[index],
            GateObservation.from_mapping(raw)
            if raw
            else GateObservation("BLOCKED" if index == 3 else "NOT_RUN", None, None, missing_note),
        )

    prerequisites = all(gate["status"] == "PASS" for gate in gates[:5])
    if pilot is None:
        add(
            GATE_IDS[5],
            GateObservation("BLOCKED", None, None, "Blocked on G1-G5 and 3-7 real pilot days."),
        )
    else:
        supplied = GateObservation.from_mapping(pilot)
        days = _finite(pilot.get("live_duration_days"), "live_duration_days")
        live = pilot.get("live_wall_clock") is True
        eligible = prerequisites and supplied.status == "PASS" and live and 3 <= days <= 7
        add(
            GATE_IDS[5],
            supplied
            if eligible
            else GateObservation(
                "BLOCKED",
                supplied.artifact_sha256,
                supplied.reviewer,
                "Pilot prerequisites or real duration not met.",
            ),
        )

    first_six = all(gate["status"] == "PASS" for gate in gates)
    if owner is None:
        add(
            GATE_IDS[6],
            GateObservation("BLOCKED", None, None, "Written owner approval not supplied."),
        )
    else:
        supplied = GateObservation.from_mapping(owner)
        eligible = first_six and supplied.status == "PASS" and owner.get("written_approval") is True
        add(
            GATE_IDS[6],
            supplied
            if eligible
            else GateObservation(
                "BLOCKED",
                supplied.artifact_sha256,
                supplied.reviewer,
                "Owner approval prerequisites not met.",
            ),
        )

    decision = "GO" if all(gate["status"] == "PASS" for gate in gates) else "NO_GO"
    return {
        "schema_version": SCHEMA_VERSION,
        "commit_sha": commit_sha,
        "config_fingerprint": config_fingerprint,
        "production_decision": decision,
        "gates": gates,
    }


def load_json_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("evidence input must be a JSON object")
    return value
