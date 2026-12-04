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
    """Aggregate continuous, ordered run segments without double counting."""
    raw_rows = list(rows)
    parsed = [ShadowSummary.from_mapping(row) for row in raw_rows]
    if not parsed:
        raise ValueError("at least one shadow summary is required")
    identities: set[str] = set()
    previous_end: datetime | None = None
    for raw, item in zip(raw_rows, parsed, strict=True):
        identity = raw.get("segment_id")
        if not isinstance(identity, str) or not identity.strip() or identity in identities:
            raise ValueError("shadow segment_id must be unique and non-empty")
        identities.add(identity)
        if previous_end is not None and item.started_at_utc != previous_end:
            raise ValueError("shadow segments must be ordered, continuous, and non-overlapping")
        previous_end = item.ended_at_utc
    return {
        "started_at_utc": min(item.started_at_utc for item in parsed).isoformat(),
        "ended_at_utc": max(item.ended_at_utc for item in parsed).isoformat(),
        "duration_hours": max(item.ended_at_utc for item in parsed).timestamp() / 3600
        - min(item.started_at_utc for item in parsed).timestamp() / 3600,
        "symbol_count": min(item.symbol_count for item in parsed),
        "candidates": sum(item.candidates for item in parsed),
        "confirmed": sum(item.confirmed for item in parsed),
        "vetoed": sum(item.vetoed for item in parsed),
        "periodic_differences": sum(item.periodic_differences for item in parsed),
        "dropped_frames": sum(item.dropped_frames for item in parsed),
        "latency_p95_ms_max": max(item.latency_p95_ms for item in parsed),
        "live_wall_clock": all(item.live_wall_clock for item in parsed),
    }


def _dependencies_ready(
    dependencies: Mapping[str, object], *, commit_sha: str, config_fingerprint: str
) -> bool:
    t2 = dependencies.get("t2")
    t4 = dependencies.get("t4")
    if not isinstance(t2, Mapping) or not isinstance(t4, Mapping):
        return False
    scorer_hash = t2.get("serialized_scorer_sha256")
    return (
        t2.get("schema_version") == "trend-t2-production-artifact-v1"
        and t2.get("production_decision") == "GO"
        and t2.get("verified") is True
        and isinstance(scorer_hash, str)
        and _SHA64.fullmatch(scorer_hash) is not None
        and t2.get("has_frozen_cdf") is True
        and t2.get("has_bucket_boundaries") is True
        and t2.get("has_veto_execution_policy") is True
        and t4.get("schema_version") == "trend-t4-production-readiness-v1"
        and t4.get("production_decision") == "GO"
        and t4.get("verified") is True
        and t4.get("commit_sha") == commit_sha
        and t4.get("config_fingerprint") == config_fingerprint
        and t4.get("serialized_scorer_sha256") == scorer_hash
        and t4.get("websocket_composed") is True
        and t4.get("periodic_shared_arbiter") is True
    )


def _rate(value: object, name: str) -> float:
    result = _finite(value, name)
    if result > 1:
        raise ValueError(f"{name} must be between zero and one")
    return result


def _pilot_acceptance_ready(pilot: Mapping[str, object], *, duration_days: float) -> bool:
    thresholds = pilot.get("approved_thresholds")
    metrics = pilot.get("acceptance_metrics")
    buckets = pilot.get("bucket_drift")
    if not isinstance(thresholds, Mapping) or not isinstance(metrics, Mapping):
        return False
    if not isinstance(buckets, list) or not buckets:
        return False
    if thresholds.get("approved") is not True:
        return False
    digest = thresholds.get("artifact_sha256")
    if not isinstance(digest, str) or _SHA64.fullmatch(digest) is None:
        return False
    precision_min = _rate(thresholds.get("precision_min"), "precision_min")
    false_positive_max = _rate(thresholds.get("false_positive_rate_max"), "false_positive_rate_max")
    missed_max = _rate(thresholds.get("missed_trend_rate_max"), "missed_trend_rate_max")
    drift_max = _rate(thresholds.get("bucket_drift_rate_max"), "bucket_drift_rate_max")
    alerts_per_day_max = _finite(thresholds.get("alerts_per_day_max"), "alerts_per_day_max")
    true_positive = _strict_int(metrics.get("true_positive"), "true_positive")
    false_positive = _strict_int(metrics.get("false_positive"), "false_positive")
    missed = _strict_int(metrics.get("missed_trends"), "missed_trends")
    reviewed = _strict_int(metrics.get("reviewed_alerts"), "reviewed_alerts")
    opportunities = _strict_int(
        metrics.get("reviewed_trend_opportunities"), "reviewed_trend_opportunities"
    )
    alert_count = _strict_int(metrics.get("alert_count"), "alert_count")
    if (
        reviewed < 30
        or opportunities < 30
        or true_positive + false_positive != reviewed
        or true_positive + missed != opportunities
    ):
        return False
    precision = true_positive / reviewed
    false_positive_rate = false_positive / reviewed
    detected_or_missed = true_positive + missed
    if detected_or_missed == 0:
        return False
    missed_rate = missed / detected_or_missed
    if (
        precision < precision_min
        or false_positive_rate > false_positive_max
        or missed_rate > missed_max
        or alert_count / duration_days > alerts_per_day_max
    ):
        return False
    seen: set[tuple[str, str]] = set()
    for row in buckets:
        if not isinstance(row, Mapping):
            return False
        liquidity = row.get("liquidity_bucket")
        volatility = row.get("volatility_bucket")
        if not isinstance(liquidity, str) or not isinstance(volatility, str):
            return False
        identity = (liquidity, volatility)
        if identity in seen:
            return False
        seen.add(identity)
        if _strict_int(row.get("sample_count"), "bucket sample_count") < 10:
            return False
        if _rate(row.get("drift_rate"), "bucket drift_rate") > drift_max:
            return False
    return True


def evaluate_gates(
    *,
    commit_sha: str,
    config_fingerprint: str,
    repository: Mapping[str, object],
    dependencies: Mapping[str, object],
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
    dependency_ok = _dependencies_ready(
        dependencies,
        commit_sha=commit_sha,
        config_fingerprint=config_fingerprint,
    )
    if repo.status == "PASS" and (
        not bool(repository.get("production_disabled")) or not dependency_ok
    ):
        repo = GateObservation(
            "BLOCKED",
            repo.artifact_sha256,
            repo.reviewer,
            "Production disabled/dependency readiness contract not met.",
        )
    add(GATE_IDS[0], repo)

    if shadow is None:
        add(GATE_IDS[1], GateObservation("NOT_RUN", None, None, "No live shadow evidence."))
    else:
        raw_segments = shadow.get("segments")
        if not isinstance(raw_segments, list) or not all(
            isinstance(item, Mapping) for item in raw_segments
        ):
            raise ValueError("shadow segments must be an array of objects")
        aggregate = summarize_shadow(raw_segments)
        supplied = GateObservation.from_mapping(shadow)
        eligible = (
            supplied.status == "PASS"
            and aggregate["live_wall_clock"] is True
            and _finite(aggregate["duration_hours"], "duration_hours") >= 24
            and _strict_int(aggregate["symbol_count"], "symbol_count") >= 20
            and aggregate["periodic_differences"] == 0
            and aggregate["dropped_frames"] == 0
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

    if telegram is None:
        add(
            GATE_IDS[3],
            GateObservation("BLOCKED", None, None, "Test-chat token and approval not supplied."),
        )
    else:
        supplied = GateObservation.from_mapping(telegram)
        required = (
            "explicit_approval",
            "test_chat_only",
            "escaping_passed",
            "length_passed",
            "timestamp_passed",
            "rate_retry_passed",
            "ambiguous_no_commit_passed",
            "success_commit_passed",
            "no_secrets_recorded",
        )
        eligible = supplied.status == "PASS" and all(telegram.get(key) is True for key in required)
        add(
            GATE_IDS[3],
            supplied
            if eligible
            else GateObservation(
                "FAIL", supplied.artifact_sha256, supplied.reviewer, "Canary cases incomplete."
            ),
        )

    if fault is None:
        add(GATE_IDS[4], GateObservation("NOT_RUN", None, None, "Fault drills not run."))
    else:
        supplied = GateObservation.from_mapping(fault)
        expected_drills = {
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
        }
        drills = fault.get("passed_drills")
        eligible = (
            supplied.status == "PASS"
            and isinstance(drills, list)
            and all(isinstance(item, str) for item in drills)
            and len(drills) == len(set(drills))
            and set(drills) == expected_drills
            and fault.get("periodic_differences") == 0
            and fault.get("rollback_verified") is True
            and fault.get("no_orphan_tasks") is True
        )
        add(
            GATE_IDS[4],
            supplied
            if eligible
            else GateObservation(
                "FAIL", supplied.artifact_sha256, supplied.reviewer, "Fault matrix incomplete."
            ),
        )

    prerequisites = all(gate["status"] == "PASS" for gate in gates[:5])
    if pilot is None:
        add(
            GATE_IDS[5],
            GateObservation("BLOCKED", None, None, "Blocked on G1-G5 and 3-7 real pilot days."),
        )
    else:
        supplied = GateObservation.from_mapping(pilot)
        raw_segments = pilot.get("segments")
        if not isinstance(raw_segments, list) or not all(
            isinstance(item, Mapping) for item in raw_segments
        ):
            raise ValueError("pilot segments must be an array of objects")
        aggregate = summarize_shadow(raw_segments)
        days = _finite(aggregate["duration_hours"], "duration_hours") / 24
        eligible = (
            prerequisites
            and supplied.status == "PASS"
            and aggregate["live_wall_clock"] is True
            and 3 <= days <= 7
            and aggregate["periodic_differences"] == 0
            and aggregate["dropped_frames"] == 0
            and _strict_int(pilot.get("reviewed_alerts"), "reviewed_alerts") >= 30
            and _strict_int(pilot.get("duplicates"), "duplicates") == 0
            and _strict_int(pilot.get("delivery_failures"), "delivery_failures") == 0
            and _strict_int(pilot.get("slo_breaches"), "slo_breaches") == 0
            and _strict_int(pilot.get("resource_isolation_failures"), "resource_isolation_failures")
            == 0
            and _finite(pilot.get("threshold_drift_percent"), "threshold_drift_percent") == 0
            and _pilot_acceptance_ready(pilot, duration_days=days)
        )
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
