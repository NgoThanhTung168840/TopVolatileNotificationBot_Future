"""Build a deterministic blind labeling packet from prepared T2 snapshots."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MINUTE_MS = 60_000
PRE_ROLL = 60
REVIEW_CANDLES = 30
SAMPLES_PER_SPLIT = 20
SAMPLES_PER_STRATUM = 5
SPLITS = ("calibration", "validation", "holdout")
STRATA = ("UP_CANDIDATE", "DOWN_CANDIDATE", "SPIKE_CHOP_CANDIDATE", "NEUTRAL_CANDIDATE")
DEFICIT_TO_STRATUM = {
    "UP": "UP_CANDIDATE",
    "DOWN": "DOWN_CANDIDATE",
    "SPIKE_REVERSAL": "SPIKE_CHOP_CANDIDATE",
    "CHOP": "SPIKE_CHOP_CANDIDATE",
    "NO_TREND": "NEUTRAL_CANDIDATE",
}


@dataclass(frozen=True, slots=True)
class Candidate:
    sample_id: str
    symbol: str
    split: str
    cutoff_ms: int
    interval_start_ms: int
    stratum: str
    rank: float


def build_label_packet(
    *,
    feature_path: Path,
    candle_path: Path,
    output_directory: Path,
    deficits: Mapping[str, int] | None = None,
    excluded_windows: Sequence[tuple[str, int, int]] = (),
) -> tuple[Path, Path]:
    if any(not symbol or start >= end for symbol, start, end in excluded_windows):
        raise ValueError("excluded windows must have symbol and increasing bounds")
    features = _load_jsonl(feature_path)
    candle_rows = _load_jsonl(candle_path)
    candles: dict[str, dict[int, Mapping[str, Any]]] = defaultdict(dict)
    for row in candle_rows:
        symbol = _string(row.get("symbol"), "candle symbol")
        open_time = _integer(row.get("open_time_ms"), "candle open time")
        if open_time in candles[symbol]:
            raise ValueError("duplicate candle identity")
        candles[symbol][open_time] = row

    split_bounds = _split_bounds(features)
    pools: dict[tuple[str, str], list[Candidate]] = defaultdict(list)
    for row in features:
        split = _string(row.get("split"), "split")
        if split not in SPLITS:
            continue
        symbol = _string(row.get("symbol"), "feature symbol")
        cutoff = _integer(row.get("candle_cutoff_time_ms"), "candle cutoff")
        interval_start = cutoff - REVIEW_CANDLES * MINUTE_MS
        if interval_start < split_bounds[split][0] or cutoff > split_bounds[split][1]:
            continue
        if not _has_complete_window(candles[symbol], cutoff):
            continue
        for stratum, rank in _mining_ranks(row).items():
            pools[(split, stratum)].append(
                Candidate(
                    sample_id=f"T2L-{split.upper()}-{symbol}-{interval_start}",
                    symbol=symbol,
                    split=split,
                    cutoff_ms=cutoff,
                    interval_start_ms=interval_start,
                    stratum=stratum,
                    rank=rank,
                )
            )

    split_quotas = _split_quotas(deficits)
    selected: list[Candidate] = []
    intervals: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for symbol, start, end in excluded_windows:
        intervals[symbol].append((start, end))
    symbol_split_count: dict[tuple[str, str], int] = defaultdict(int)
    for split in SPLITS:
        for stratum in STRATA:
            required = split_quotas[split].get(stratum, 0)
            if required == 0:
                continue
            candidates = sorted(
                pools[(split, stratum)], key=lambda item: (-item.rank, item.symbol, item.cutoff_ms)
            )
            chosen = 0
            for item in candidates:
                if symbol_split_count[(item.symbol, split)] >= 2:
                    continue
                start = item.interval_start_ms
                end = item.cutoff_ms
                if any(
                    start < existing_end and end > existing_start
                    for existing_start, existing_end in intervals[item.symbol]
                ):
                    continue
                selected.append(item)
                intervals[item.symbol].append((start, end))
                symbol_split_count[(item.symbol, split)] += 1
                chosen += 1
                if chosen == required:
                    break
            if chosen != required:
                raise ValueError(
                    f"insufficient non-overlapping samples for {split}/{stratum}: "
                    f"{chosen}/{required}"
                )

    if len(selected) != len(SPLITS) * SAMPLES_PER_SPLIT:
        raise AssertionError("unexpected label packet size")
    selected.sort(key=lambda item: (SPLITS.index(item.split), item.interval_start_ms, item.symbol))
    packet_samples: list[Mapping[str, Any]] = []
    manifest_samples: list[Mapping[str, Any]] = []
    for item in selected:
        window_start = item.cutoff_ms - (PRE_ROLL + REVIEW_CANDLES) * MINUTE_MS
        ordered = [
            candles[item.symbol][window_start + index * MINUTE_MS]
            for index in range(PRE_ROLL + REVIEW_CANDLES)
        ]
        source_hash = _sha256_json(ordered)
        packet_samples.append(
            {
                "sample_id": item.sample_id,
                "symbol": item.symbol,
                "dataset_split": item.split.upper(),
                "pre_roll_count": PRE_ROLL,
                "review_count": REVIEW_CANDLES,
                "interval_start_ms": item.interval_start_ms,
                "interval_end_ms": item.cutoff_ms - 1,
                "source_sha256": source_hash,
                "candles": ordered,
            }
        )
        manifest_samples.append(
            {
                "sample_id": item.sample_id,
                "mining_stratum": item.stratum,
                "mining_rank": item.rank,
                "source_sha256": source_hash,
            }
        )

    packet = {
        "schema_version": "trend-t2-blind-label-packet-v1",
        "blind": True,
        "labels_present": False,
        "sample_count": len(packet_samples),
        "samples": packet_samples,
    }
    packet_hash = _sha256_json(packet)
    manifest = {
        "schema_version": "trend-t2-label-mining-manifest-v1",
        "blind_packet_sha256": packet_hash,
        "sample_count": len(manifest_samples),
        "split_counts": {
            split.upper(): sum(item.split == split for item in selected) for split in SPLITS
        },
        "stratum_counts": {
            stratum: sum(item.stratum == stratum for item in selected) for stratum in STRATA
        },
        "input_deficits": dict(deficits) if deficits is not None else None,
        "excluded_window_count": len(excluded_windows),
        "split_stratum_quotas": {
            split.upper(): dict(split_quotas[split]) for split in SPLITS
        },
        "samples": manifest_samples,
        "notice": "Mining hints are not ground-truth labels and must remain hidden from reviewers.",
    }
    target = output_directory.resolve()
    target.mkdir(parents=True, exist_ok=False)
    packet_path = target / "blind-packet.json"
    manifest_path = target / "mining-manifest.json"
    packet_path.write_text(_json(packet) + "\n", encoding="utf-8")
    manifest_path.write_text(_json(manifest) + "\n", encoding="utf-8")
    return packet_path, manifest_path


def _split_quotas(deficits: Mapping[str, int] | None) -> Mapping[str, Mapping[str, int]]:
    if deficits is None:
        return {
            split: {stratum: SAMPLES_PER_STRATUM for stratum in STRATA} for split in SPLITS
        }
    unknown = set(deficits) - {"UP", "DOWN", "SPIKE_REVERSAL", "CHOP", "NO_TREND", "INSUFFICIENT"}
    if unknown:
        raise ValueError(f"unsupported deficit labels: {sorted(unknown)}")
    weights = {stratum: 0 for stratum in STRATA}
    for label, stratum in DEFICIT_TO_STRATUM.items():
        value = deficits.get(label, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("deficits must be non-negative integers")
        weights[stratum] += value
    if not any(weights.values()):
        raise ValueError("label targets already met; no packet is required")
    per_split = _largest_remainder(weights, SAMPLES_PER_SPLIT)
    return {split: dict(per_split) for split in SPLITS}


def _largest_remainder(weights: Mapping[str, int], capacity: int) -> Mapping[str, int]:
    total = sum(weights.values())
    raw = {key: capacity * value / total for key, value in weights.items()}
    result = {key: math.floor(value) for key, value in raw.items()}
    remaining = capacity - sum(result.values())
    order = sorted(weights, key=lambda key: (-(raw[key] - result[key]), STRATA.index(key)))
    for key in order[:remaining]:
        result[key] += 1
    return result


def _split_bounds(features: Sequence[Mapping[str, Any]]) -> Mapping[str, tuple[int, int]]:
    grouped: dict[str, list[int]] = defaultdict(list)
    for row in features:
        split = _string(row.get("split"), "split")
        if split in SPLITS:
            grouped[split].append(_integer(row.get("candle_cutoff_time_ms"), "cutoff"))
    if any(not grouped[split] for split in SPLITS):
        raise ValueError("all three temporal splits are required")
    return {split: (min(grouped[split]), max(grouped[split])) for split in SPLITS}


def _has_complete_window(candles: Mapping[int, Mapping[str, Any]], cutoff: int) -> bool:
    start = cutoff - (PRE_ROLL + REVIEW_CANDLES) * MINUTE_MS
    return all(start + index * MINUTE_MS in candles for index in range(PRE_ROLL + REVIEW_CANDLES))


def _mining_ranks(row: Mapping[str, Any]) -> Mapping[str, float]:
    features = row.get("features")
    if not isinstance(features, Mapping) or not isinstance(features.get("windows"), list):
        raise ValueError("feature windows are required")
    windows = features["windows"]
    primary = next(
        (item for item in windows if isinstance(item, Mapping) and item.get("minutes") == 5), None
    )
    confirmation = next(
        (item for item in windows if isinstance(item, Mapping) and item.get("minutes") == 10), None
    )
    if not isinstance(primary, Mapping) or not isinstance(confirmation, Mapping):
        raise ValueError("W5/W10 features are required")
    direction = _string(primary.get("direction"), "W5 direction")
    w10_direction = _string(confirmation.get("direction"), "W10 direction")
    slope = _float(primary.get("slope_strength"), "slope")
    return_vol = _float(primary.get("return_vol_strength"), "return vol")
    efficiency = _float(primary.get("efficiency"), "efficiency")
    progressive = _float(primary.get("progressive"), "progressive")
    fit = _float(primary.get("r_squared"), "r squared")
    single = _float(primary.get("single_candle_contribution"), "single contribution")
    pullback = _float(primary.get("pullback"), "pullback")
    trend_rank = (
        slope
        + return_vol
        + efficiency
        + progressive
        + fit
        + (0.5 if w10_direction == direction else 0)
    )
    return {
        "UP_CANDIDATE": trend_rank if direction == "UP" else -trend_rank,
        "DOWN_CANDIDATE": trend_rank if direction == "DOWN" else -trend_rank,
        "SPIKE_CHOP_CANDIDATE": max(single, pullback) + (1.0 - min(1.0, efficiency)),
        "NEUTRAL_CANDIDATE": 1.0 / (1.0 + slope + return_vol) + (1.0 - min(1.0, efficiency)),
    }


def _load_jsonl(path: Path) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError(f"{path.name}:{number} is not an object")
            rows.append(payload)
    return rows


def _integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return int(value)


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _float(value: Any, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if math.isnan(parsed):
        raise ValueError(f"{name} cannot be NaN")
    if math.isinf(parsed):
        return math.copysign(1_000_000_000_000.0, parsed)
    return parsed


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()
