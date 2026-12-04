"""Build and audit a local T0 reviewer pool from public Binance USD-M klines.

Raw candles and reviewer packets are intentionally written under an ignored directory.
Nothing in this module is imported by the production runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

MINUTE_MS = 60_000
DAY_MS = 86_400_000
BINANCE_KLINES = "https://fapi.binance.com/fapi/v1/klines"
STRATA = (
    "UP_CANDIDATE",
    "DOWN_CANDIDATE",
    "SPIKE_CANDIDATE",
    "CHOP_CANDIDATE",
    "NO_TREND_CANDIDATE",
)
LABELS = ("UP", "DOWN", "NO_TREND", "SPIKE_REVERSAL", "CHOP", "INSUFFICIENT")
SPLITS = ("CALIBRATION", "VALIDATION", "HOLDOUT")


@dataclass(frozen=True)
class Candle:
    open_time_ms: int
    open: str
    high: str
    low: str
    close: str
    quote_volume: str
    trade_count: int


@dataclass(frozen=True)
class Candidate:
    sample_id: str
    symbol: str
    start_time_ms: int
    end_time_ms: int
    stratum: str
    source_sha256: str
    candles: tuple[Candle, ...]
    interval_offset: int


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("boolean is not numeric")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid decimal") from exc
    if not parsed.is_finite():
        raise ValueError("non-finite decimal")
    return parsed


def parse_candle(raw: Sequence[Any]) -> Candle:
    if len(raw) != 12:
        raise ValueError("kline must contain exactly 12 fields")
    open_time = raw[0]
    close_time = raw[6]
    trades = raw[8]
    if isinstance(open_time, bool) or not isinstance(open_time, int):
        raise ValueError("invalid open time")
    if isinstance(close_time, bool) or not isinstance(close_time, int):
        raise ValueError("invalid close time")
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < 0:
        raise ValueError("invalid trade count")
    if open_time % MINUTE_MS or close_time != open_time + MINUTE_MS - 1:
        raise ValueError("misaligned candle")
    open_, high, low, close = (_decimal(raw[index]) for index in range(1, 5))
    quote_volume = _decimal(raw[7])
    if min(open_, high, low, close) <= 0 or quote_volume < 0:
        raise ValueError("invalid non-positive market value")
    if high < max(open_, close, low) or low > min(open_, close, high):
        raise ValueError("invalid OHLC")
    return Candle(
        open_time_ms=open_time,
        open=str(open_),
        high=str(high),
        low=str(low),
        close=str(close),
        quote_volume=str(quote_volume),
        trade_count=trades,
    )


def validate_series(candles: Sequence[Candle]) -> None:
    if not candles:
        raise ValueError("empty candle series")
    for previous, current in itertools.pairwise(candles):
        if current.open_time_ms - previous.open_time_ms != MINUTE_MS:
            raise ValueError("candle gap or duplicate")


def canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _features(window: Sequence[Candle]) -> tuple[float, float, float, float]:
    closes = [float(candle.close) for candle in window]
    steps = [current - previous for previous, current in itertools.pairwise(closes)]
    net = closes[-1] / closes[0] - 1.0
    path = sum(abs(step) for step in steps)
    efficiency = abs(closes[-1] - closes[0]) / path if path else 0.0
    denominator = abs(closes[-1] - closes[0])
    dominance = (
        max((abs(step) for step in steps), default=0.0) / denominator if denominator else math.inf
    )
    max_step_return = max(
        (abs(step / previous) for step, previous in zip(steps, closes, strict=False)), default=0.0
    )
    return net, efficiency, dominance, max_step_return


def classify_stratum(window: Sequence[Candle]) -> str | None:
    net, efficiency, dominance, max_step = _features(window)
    if max_step >= 0.05 and dominance >= 1.50:
        return "SPIKE_CANDIDATE"
    if abs(net) >= 0.015 and efficiency < 0.45:
        return "CHOP_CANDIDATE"
    if net >= 0.025 and efficiency >= 0.60 and dominance <= 0.65:
        return "UP_CANDIDATE"
    if net <= -0.025 and efficiency >= 0.60 and dominance <= 0.65:
        return "DOWN_CANDIDATE"
    if abs(net) <= 0.0075:
        return "NO_TREND_CANDIDATE"
    return None


def mine_candidates(
    symbol: str,
    candles: Sequence[Candle],
    *,
    window_minutes: int = 30,
    stride_minutes: int = 15,
) -> list[Candidate]:
    validate_series(candles)
    if window_minutes < 15 or stride_minutes < 1:
        raise ValueError("invalid mining window or stride")
    output: list[Candidate] = []
    pre_roll = 75
    for start in range(pre_roll, len(candles) - window_minutes + 1, stride_minutes):
        window = tuple(candles[start : start + window_minutes])
        packet_candles = tuple(candles[start - pre_roll : start + window_minutes])
        stratum = classify_stratum(window[-15:])
        if stratum is None:
            continue
        start_ms = window[0].open_time_ms
        sample_id = f"T0-{symbol}-{start_ms}"
        output.append(
            Candidate(
                sample_id=sample_id,
                symbol=symbol,
                start_time_ms=start_ms,
                end_time_ms=window[-1].open_time_ms + MINUTE_MS,
                stratum=stratum,
                source_sha256="",
                candles=packet_candles,
                interval_offset=pre_roll,
            )
        )
    return output


def balanced_select(candidates: Iterable[Candidate], quotas: dict[str, int]) -> list[Candidate]:
    buckets: dict[str, list[Candidate]] = defaultdict(list)
    for candidate in candidates:
        buckets[candidate.stratum].append(candidate)
    selected: list[Candidate] = []
    per_symbol: Counter[str] = Counter()
    for stratum in STRATA:
        target = quotas.get(stratum, 0)
        ordered = sorted(buckets[stratum], key=lambda item: (item.start_time_ms, item.sample_id))
        chosen: list[Candidate] = []
        while ordered and len(chosen) < target:
            choice_index = min(
                range(len(ordered)),
                key=lambda index: (
                    per_symbol[ordered[index].symbol],
                    ordered[index].start_time_ms,
                    ordered[index].sample_id,
                ),
            )
            choice = ordered.pop(choice_index)
            if any(
                existing.symbol == choice.symbol
                and abs(existing.start_time_ms - choice.start_time_ms) < 90 * MINUTE_MS
                for existing in chosen
            ):
                continue
            selected.append(choice)
            chosen.append(choice)
            per_symbol[choice.symbol] += 1
    return sorted(selected, key=lambda item: (item.symbol, item.start_time_ms))


def supplemental_select(
    candidates: Iterable[Candidate],
    existing_packets: Sequence[dict[str, Any]],
    *,
    quotas: dict[str, int],
) -> list[Candidate]:
    existing_ids = {str(item["sample_id"]) for item in existing_packets}
    occupied: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in existing_packets:
        occupied[str(item["symbol"])].append((int(item["start_time_ms"]), int(item["end_time_ms"])))
    selected: list[Candidate] = []
    per_symbol: Counter[str] = Counter()
    for stratum in ("UP_CANDIDATE", "DOWN_CANDIDATE"):
        target = quotas.get(stratum, 0)
        pool = sorted(
            (
                item
                for item in candidates
                if item.stratum == stratum and item.sample_id not in existing_ids
            ),
            key=lambda item: (item.start_time_ms, item.sample_id),
        )
        chosen = 0
        while pool and chosen < target:
            index = min(
                range(len(pool)),
                key=lambda position: (
                    per_symbol[pool[position].symbol],
                    pool[position].start_time_ms,
                    pool[position].sample_id,
                ),
            )
            candidate = pool.pop(index)
            if any(
                candidate.start_time_ms - end < 90 * MINUTE_MS
                and start - candidate.end_time_ms < 90 * MINUTE_MS
                for start, end in occupied[candidate.symbol]
            ):
                continue
            selected.append(candidate)
            occupied[candidate.symbol].append((candidate.start_time_ms, candidate.end_time_ms))
            per_symbol[candidate.symbol] += 1
            chosen += 1
    return sorted(selected, key=lambda item: (item.symbol, item.start_time_ms))


def split_for(symbol: str, start_time_ms: int) -> str:
    del start_time_ms
    digest = hashlib.sha256(symbol.encode()).digest()[0]
    percentile = digest / 256
    if percentile < 0.60:
        return "CALIBRATION"
    if percentile < 0.80:
        return "VALIDATION"
    return "HOLDOUT"


def reviewer_packet(candidate: Candidate) -> dict[str, Any]:
    serialized = [asdict(candle) for candle in candidate.candles]
    source_sha256 = canonical_sha256(serialized)
    return {
        "sample_id": candidate.sample_id,
        "symbol": candidate.symbol,
        "start_time_ms": candidate.start_time_ms,
        "end_time_ms": candidate.end_time_ms,
        "source_sha256": source_sha256,
        "dataset_split": split_for(candidate.symbol, candidate.start_time_ms),
        "pre_roll_candles": candidate.interval_offset,
        "progressive_reveal": True,
        "candles": serialized,
        "review": {
            "label": None,
            "onset_time_ms": None,
            "confirmable_time_ms": None,
            "end_time_ms": None,
            "confidence": None,
            "reason": None,
        },
    }


def insufficient_packets(candidates: Sequence[Candidate], count: int = 20) -> list[dict[str, Any]]:
    packets: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates[:count]):
        packet = reviewer_packet(candidate)
        candles = packet["candles"]
        if not isinstance(candles, list) or len(candles) < candidate.interval_offset + 2:
            continue
        removed = candles.pop(candidate.interval_offset)
        packet["sample_id"] = f"{candidate.sample_id}-GAP-{index:02d}"
        packet["source_sha256"] = canonical_sha256(candles)
        packet["contract_mutation"] = {
            "type": "REMOVED_MINUTE",
            "removed_open_time_ms": removed["open_time_ms"],
            "derived_from_public_sample": candidate.sample_id,
        }
        packets.append(packet)
    return packets


def progressive_reveal(packet: dict[str, Any], evaluation_time_ms: int) -> dict[str, Any]:
    revealed: dict[str, Any] = json.loads(json.dumps(packet, ensure_ascii=False))
    candles = revealed.get("candles")
    if not isinstance(candles, list):
        raise ValueError("packet candles must be a list")
    revealed["candles"] = [
        item
        for item in candles
        if isinstance(item, dict)
        and isinstance(item.get("open_time_ms"), int)
        and int(item["open_time_ms"]) + MINUTE_MS - 1 <= evaluation_time_ms
    ]
    revealed["revealed_through_ms"] = evaluation_time_ms
    return revealed


def validate_label_record(record: dict[str, Any]) -> None:
    required = {
        "sample_id",
        "symbol",
        "label",
        "onset_time_ms",
        "confirmable_time_ms",
        "end_time_ms",
        "reviewer",
        "confidence",
        "reason",
        "source_sha256",
        "dataset_split",
    }
    if set(record) != required:
        raise ValueError("label record fields do not match contract")
    if record["label"] not in LABELS or record["dataset_split"] not in SPLITS:
        raise ValueError("invalid label or split")
    if record["confidence"] not in {"LOW", "MEDIUM", "HIGH"}:
        raise ValueError("invalid confidence")
    onset, confirmable, end = (
        record[name] for name in ("onset_time_ms", "confirmable_time_ms", "end_time_ms")
    )
    if any(
        isinstance(item, bool) or not isinstance(item, int) for item in (onset, confirmable, end)
    ):
        raise ValueError("label timestamps must be integers")
    if not onset <= confirmable <= end:
        raise ValueError("label timestamps must satisfy onset<=confirmable<=end")


def audit_labels(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(str(record.get("label")) for record in records)
    symbols = Counter(str(record.get("symbol")) for record in records)
    total = len(records)
    temporal_errors = 0
    for record in records:
        try:
            validate_label_record(record)
        except (KeyError, TypeError, ValueError):
            temporal_errors += 1
    minimums = {
        "UP": 40,
        "DOWN": 40,
        "SPIKE_REVERSAL": 40,
        "CHOP": 40,
        "NO_TREND": 80,
        "INSUFFICIENT": 20,
    }
    failures = {
        label: required - counts[label]
        for label, required in minimums.items()
        if counts[label] < required
    }
    concentration = max(symbols.values(), default=0) / total if total else 1.0
    return {
        "total": total,
        "counts": dict(sorted(counts.items())),
        "symbol_count": len(symbols),
        "max_symbol_concentration": concentration,
        "temporal_errors": temporal_errors,
        "minimum_shortfalls": failures,
        "passes_minimums": not failures
        and len(symbols) >= 20
        and concentration <= 0.15
        and temporal_errors == 0,
    }


def cohen_kappa(labels_a: Sequence[str], labels_b: Sequence[str]) -> float:
    if len(labels_a) != len(labels_b) or not labels_a:
        raise ValueError("review vectors must have equal non-zero length")
    unknown = (set(labels_a) | set(labels_b)) - set(LABELS)
    if unknown:
        raise ValueError(f"unknown labels: {sorted(unknown)}")
    size = len(labels_a)
    observed = sum(left == right for left, right in zip(labels_a, labels_b, strict=True)) / size
    counts_a, counts_b = Counter(labels_a), Counter(labels_b)
    expected = sum((counts_a[label] / size) * (counts_b[label] / size) for label in LABELS)
    if expected == 1.0:
        return 1.0 if observed == 1.0 else 0.0
    return (observed - expected) / (1.0 - expected)


def audit_reviews(
    review_a: Sequence[dict[str, Any]], review_b: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    map_a = {str(item["sample_id"]): str(item["label"]) for item in review_a}
    map_b = {str(item["sample_id"]): str(item["label"]) for item in review_b}
    if set(map_a) != set(map_b):
        raise ValueError("review sample sets differ")
    ids = sorted(map_a)
    kappa = cohen_kappa([map_a[item] for item in ids], [map_b[item] for item in ids])
    disagreements = [item for item in ids if map_a[item] != map_b[item]]
    coverage_a, coverage_b = set(map_a.values()), set(map_b.values())
    covers_all_labels = set(LABELS) <= coverage_a and set(LABELS) <= coverage_b
    return {
        "sample_count": len(ids),
        "kappa": kappa,
        "covers_all_labels": covers_all_labels,
        "passes_kappa": kappa >= 0.70 and covers_all_labels,
        "disagreements": disagreements,
    }


def audit_split_leakage(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    group_splits: dict[tuple[str, int], set[str]] = defaultdict(set)
    by_symbol: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for record in records:
        symbol = str(record["symbol"])
        start, end, split = (
            int(record["start_time_ms"]),
            int(record["end_time_ms"]),
            str(record["dataset_split"]),
        )
        group_splits[(symbol, start // DAY_MS)].add(split)
        by_symbol[symbol].append((start, end, split))
    mixed_groups = [
        f"{symbol}:{day}" for (symbol, day), splits in group_splits.items() if len(splits) > 1
    ]
    purge_violations: list[str] = []
    for symbol, intervals in by_symbol.items():
        ordered = sorted(intervals)
        for left, right in itertools.pairwise(ordered):
            if left[2] != right[2] and right[0] - left[1] < 90 * MINUTE_MS:
                purge_violations.append(f"{symbol}:{left[0]}:{right[0]}")
    return {
        "mixed_groups": mixed_groups,
        "purge_violations": purge_violations,
        "passes": not mixed_groups and not purge_violations,
    }


def normalize_reviewer_records(
    packets: Sequence[dict[str, Any]], reviewer_name: str
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for packet in packets:
        review_value = packet.get("review")
        review = review_value if isinstance(review_value, dict) else packet
        record = {
            "sample_id": packet["sample_id"],
            "symbol": packet["symbol"],
            "label": review.get("label"),
            "onset_time_ms": review.get("onset_time_ms"),
            "confirmable_time_ms": review.get("confirmable_time_ms"),
            "end_time_ms": review.get("end_time_ms"),
            "reviewer": reviewer_name,
            "confidence": review.get("confidence"),
            "reason": review.get("reason"),
            "source_sha256": packet["source_sha256"],
            "dataset_split": packet["dataset_split"],
        }
        validate_label_record(record)
        normalized.append(record)
    return normalized


def merge_review_outputs(
    base_packets: Sequence[dict[str, Any]], outputs: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_id = {str(item["sample_id"]): item for item in outputs}
    base_ids = {str(item["sample_id"]) for item in base_packets}
    if base_ids != set(by_id):
        missing = sorted(base_ids - set(by_id))
        extra = sorted(set(by_id) - base_ids)
        raise ValueError(f"review output sample mismatch missing={missing} extra={extra}")
    merged: list[dict[str, Any]] = []
    for base in base_packets:
        sample_id = str(base["sample_id"])
        output = by_id[sample_id]
        review_value = output.get("review")
        review = review_value if isinstance(review_value, dict) else output
        packet = json.loads(json.dumps(base, ensure_ascii=False))
        packet["review"] = {
            "label": review.get("label"),
            "onset_time_ms": review.get("onset_time_ms"),
            "confirmable_time_ms": review.get("confirmable_time_ms"),
            "end_time_ms": review.get("end_time_ms"),
            "confidence": review.get("confidence"),
            "reason": review.get("reason"),
        }
        merged.append(packet)
    return merged


def _class_agreement(
    review_a: Sequence[dict[str, Any]], review_b: Sequence[dict[str, Any]]
) -> dict[str, dict[str, int]]:
    map_a = {str(item["sample_id"]): str(item["label"]) for item in review_a}
    map_b = {str(item["sample_id"]): str(item["label"]) for item in review_b}
    return {
        label: {
            "reviewer_a": sum(value == label for value in map_a.values()),
            "reviewer_b": sum(value == label for value in map_b.values()),
            "agreed": sum(map_a[item] == label and map_b[item] == label for item in map_a),
        }
        for label in LABELS
    }


def _packet_integrity(packets: Sequence[dict[str, Any]]) -> dict[str, Any]:
    invalid: list[str] = []
    for packet in packets:
        candles = packet.get("candles")
        if not isinstance(candles, list) or canonical_sha256(candles) != packet.get(
            "source_sha256"
        ):
            invalid.append(str(packet.get("sample_id")))
    return {"sample_count": len(packets), "invalid_source_hashes": invalid, "passes": not invalid}


def generate_evidence(
    dataset_dir: Path, reviewer_a_path: Path, reviewer_b_path: Path
) -> dict[str, Any]:
    base_path = dataset_dir / "review" / "reviewer-a.json"
    base_packets = json.loads(base_path.read_text(encoding="utf-8"))
    outputs_a = json.loads(reviewer_a_path.read_text(encoding="utf-8"))
    outputs_b = json.loads(reviewer_b_path.read_text(encoding="utf-8"))
    if not all(isinstance(value, list) for value in (base_packets, outputs_a, outputs_b)):
        raise ValueError("reviewer output must be a JSON array")
    packets_a = merge_review_outputs(base_packets, outputs_a)
    packets_b = merge_review_outputs(base_packets, outputs_b)
    normalized_a = normalize_reviewer_records(packets_a, "A")
    normalized_b = normalize_reviewer_records(packets_b, "B")
    label_a, label_b = audit_labels(normalized_a), audit_labels(normalized_b)
    integrity_a, integrity_b = _packet_integrity(packets_a), _packet_integrity(packets_b)
    split_records = [
        {
            "symbol": item["symbol"],
            "start_time_ms": item["start_time_ms"],
            "end_time_ms": item["end_time_ms"],
            "dataset_split": item["dataset_split"],
        }
        for item in packets_a
    ]
    review_report = audit_reviews(normalized_a, normalized_b)
    split_report = audit_split_leakage(split_records)
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    return {
        "schema_version": "t0-evidence-v1",
        "dataset_manifest_sha256": canonical_sha256(manifest),
        "reviewer_a": label_a,
        "reviewer_b": label_b,
        "agreement": review_report,
        "per_class_agreement": _class_agreement(normalized_a, normalized_b),
        "packet_integrity": {"reviewer_a": integrity_a, "reviewer_b": integrity_b},
        "split_audit": split_report,
        "passes": bool(
            label_a["passes_minimums"]
            and label_b["passes_minimums"]
            and review_report["passes_kappa"]
            and integrity_a["passes"]
            and integrity_b["passes"]
            and split_report["passes"]
        ),
    }


def _continuous_audit(dataset_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    continuous = manifest["continuous_corpus"]
    invalid_hashes: list[str] = []
    short_symbols: list[str] = []
    for capture in continuous["captures"]:
        symbol = str(capture["symbol"])
        path = dataset_dir / "continuous" / f"{symbol}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        if canonical_sha256(payload) != capture["sha256"]:
            invalid_hashes.append(symbol)
        if len(payload) < 24 * 60:
            short_symbols.append(symbol)
    symbol_count = len(continuous["captures"])
    return {
        "symbol_count": symbol_count,
        "invalid_hashes": invalid_hashes,
        "shorter_than_24h": short_symbols,
        "passes": symbol_count >= 20 and not invalid_hashes and not short_symbols,
    }


def _owner_reference_audit(path: Path) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    failures: list[str] = []
    for sample in manifest["samples"]:
        sample_id = str(sample["sample_id"])
        expected_fetch = int(sample["start_time_ms"]) - 75 * MINUTE_MS
        digest = str(sample.get("preroll_payload_sha256", ""))
        expected_count = (int(sample["end_time_ms"]) - expected_fetch) // MINUTE_MS + 1
        if int(sample.get("fetch_start_time_ms", -1)) != expected_fetch:
            failures.append(f"{sample_id}:fetch_start")
        if int(sample.get("verified_candle_count_with_75m_preroll", -1)) != expected_count:
            failures.append(f"{sample_id}:count")
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            failures.append(f"{sample_id}:checksum")
    return {
        "sample_count": len(manifest["samples"]),
        "failures": failures,
        "passes": len(manifest["samples"]) >= 4 and not failures,
    }


def generate_combined_evidence(
    dataset_dir: Path,
    packet_paths: Sequence[Path],
    reviewer_a_paths: Sequence[Path],
    reviewer_b_paths: Sequence[Path],
    owner_reference_path: Path,
) -> dict[str, Any]:
    if not (len(packet_paths) == len(reviewer_a_paths) == len(reviewer_b_paths)):
        raise ValueError("packet and reviewer path counts must match")
    combined_packets: list[dict[str, Any]] = []
    normalized_a: list[dict[str, Any]] = []
    normalized_b: list[dict[str, Any]] = []
    seen: set[str] = set()
    overlaps: list[str] = []
    for packet_path, path_a, path_b in zip(
        packet_paths, reviewer_a_paths, reviewer_b_paths, strict=True
    ):
        packets = json.loads(packet_path.read_text(encoding="utf-8"))
        output_a = json.loads(path_a.read_text(encoding="utf-8"))
        output_b = json.loads(path_b.read_text(encoding="utf-8"))
        for packet in packets:
            sample_id = str(packet["sample_id"])
            if sample_id in seen:
                overlaps.append(sample_id)
            seen.add(sample_id)
        merged_a = merge_review_outputs(packets, output_a)
        merged_b = merge_review_outputs(packets, output_b)
        combined_packets.extend(packets)
        normalized_a.extend(normalize_reviewer_records(merged_a, "A"))
        normalized_b.extend(normalize_reviewer_records(merged_b, "B"))
    label_a, label_b = audit_labels(normalized_a), audit_labels(normalized_b)
    agreement = audit_reviews(normalized_a, normalized_b)
    integrity = _packet_integrity(combined_packets)
    split_records = [
        {
            "symbol": item["symbol"],
            "start_time_ms": item["start_time_ms"],
            "end_time_ms": item["end_time_ms"],
            "dataset_split": item["dataset_split"],
        }
        for item in combined_packets
    ]
    split = audit_split_leakage(split_records)
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    continuous = _continuous_audit(dataset_dir, manifest)
    owner = _owner_reference_audit(owner_reference_path)
    return {
        "schema_version": "t0-final-evidence-v1",
        "sample_count": len(combined_packets),
        "sample_id_overlaps": overlaps,
        "reviewer_a": label_a,
        "reviewer_b": label_b,
        "agreement": agreement,
        "per_class_agreement": _class_agreement(normalized_a, normalized_b),
        "packet_integrity": integrity,
        "split_audit": split,
        "continuous_corpus": continuous,
        "owner_references": owner,
        "passes": bool(
            not overlaps
            and label_a["passes_minimums"]
            and label_b["passes_minimums"]
            and agreement["passes_kappa"]
            and integrity["passes"]
            and split["passes"]
            and continuous["passes"]
            and owner["passes"]
        ),
    }


def combined_audit_command(args: argparse.Namespace) -> int:
    evidence = generate_combined_evidence(
        Path(args.dataset_dir),
        [Path(item) for item in args.packet],
        [Path(item) for item in args.reviewer_a],
        [Path(item) for item in args.reviewer_b],
        Path(args.owner_references),
    )
    _write_json(Path(args.output), evidence)
    print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
    return 0 if evidence["passes"] else 2


def audit_command(args: argparse.Namespace) -> int:
    evidence = generate_evidence(
        Path(args.dataset_dir), Path(args.reviewer_a), Path(args.reviewer_b)
    )
    _write_json(Path(args.output), evidence)
    print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
    return 0 if evidence["passes"] else 2


def supplement_command(args: argparse.Namespace) -> int:
    dataset_dir = Path(args.dataset_dir)
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    continuous_start = int(manifest["continuous_corpus"]["start_ms"])
    existing_packets = json.loads(
        (dataset_dir / "review" / "reviewer-a.json").read_text(encoding="utf-8")
    )
    for exclude_path in args.exclude_packet:
        excluded = json.loads(Path(exclude_path).read_text(encoding="utf-8"))
        if not isinstance(excluded, list):
            raise ValueError("excluded packet must be a JSON array")
        existing_packets.extend(excluded)
    all_candidates: list[Candidate] = []
    for raw_path in sorted((dataset_dir / "raw").glob("*.json")):
        cached = json.loads(raw_path.read_text(encoding="utf-8"))
        candles = [Candle(**item) for item in cached]
        mining = [item for item in candles if item.open_time_ms < continuous_start]
        if len(mining) >= 105:
            all_candidates.extend(mine_candidates(raw_path.stem, mining))
    expected = {
        "UP_CANDIDATE": args.up_count,
        "DOWN_CANDIDATE": args.down_count,
    }
    selected = supplemental_select(all_candidates, existing_packets, quotas=expected)
    packets = [reviewer_packet(candidate) for candidate in selected]
    counts = Counter(item.stratum for item in selected)
    shortfalls = {
        label: count - counts[label] for label, count in expected.items() if counts[label] < count
    }
    if shortfalls and not args.allow_shortfall:
        raise ValueError(f"supplemental pool shortfall counts={dict(counts)} expected={expected}")
    review_dir = dataset_dir / "review"
    path_a = review_dir / f"{args.name}-a.json"
    path_b = review_dir / f"{args.name}-b.json"
    _write_json(path_a, packets)
    _write_json(path_b, packets)
    split_records = [
        {
            "symbol": item["symbol"],
            "start_time_ms": item["start_time_ms"],
            "end_time_ms": item["end_time_ms"],
            "dataset_split": item["dataset_split"],
        }
        for item in [*existing_packets, *packets]
    ]
    supplement_manifest = {
        "schema_version": "t0-supplement-v1",
        "source_dataset_manifest_sha256": canonical_sha256(manifest),
        "counts": dict(sorted(counts.items())),
        "requested_counts": expected,
        "shortfalls": shortfalls,
        "pool_exhausted": bool(shortfalls),
        "sample_count": len(packets),
        "symbols": sorted({str(item["symbol"]) for item in packets}),
        "packet_sha256": canonical_sha256(packets),
        "packets_identical_at_creation": path_a.read_bytes() == path_b.read_bytes(),
        "packet_integrity": _packet_integrity(packets),
        "split_audit_with_base": audit_split_leakage(split_records),
        "continuous_corpus_used": False,
    }
    _write_json(dataset_dir / "evidence" / f"{args.name}-manifest.json", supplement_manifest)
    print(json.dumps(supplement_manifest, ensure_ascii=False, sort_keys=True))
    return 0


def fetch_klines(client: httpx.Client, symbol: str, start_ms: int, end_ms: int) -> list[Candle]:
    candles: list[Candle] = []
    cursor = start_ms
    while cursor <= end_ms:
        response: httpx.Response | None = None
        for attempt in range(6):
            response = client.get(
                BINANCE_KLINES,
                params={
                    "symbol": symbol,
                    "interval": "1m",
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": 1500,
                },
            )
            if response.status_code != 429:
                break
            retry_after = float(response.headers.get("Retry-After", "1"))
            time.sleep(max(retry_after, 2**attempt))
        if response is None:
            raise AssertionError("request loop did not execute")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("unexpected Binance payload")
        page = [parse_candle(raw) for raw in payload]
        if not page:
            break
        candles.extend(page)
        next_cursor = page[-1].open_time_ms + MINUTE_MS
        if next_cursor <= cursor:
            raise ValueError("pagination did not advance")
        cursor = next_cursor
    if candles:
        validate_series(candles)
    return candles


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _parse_utc(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return int(parsed.astimezone(UTC).timestamp() * 1000)


def collect(args: argparse.Namespace) -> int:
    output = Path(args.output)
    symbols = sorted({item.strip().upper() for item in args.symbols.split(",") if item.strip()})
    if len(symbols) < 20:
        raise ValueError("at least 20 symbols are required")
    start_ms, end_ms = _parse_utc(args.start), _parse_utc(args.end)
    if end_ms <= start_ms:
        raise ValueError("end must be after start")
    all_candidates: list[Candidate] = []
    captures: list[dict[str, Any]] = []
    continuous_start = start_ms + int((end_ms - start_ms) * 0.80)
    continuous_captures: list[dict[str, Any]] = []
    with httpx.Client(
        timeout=30.0, headers={"User-Agent": "TopFuturesNotificationBot-T0/1"}
    ) as client:
        for symbol in symbols:
            raw_path = output / "raw" / f"{symbol}.json"
            if raw_path.exists():
                cached = json.loads(raw_path.read_text(encoding="utf-8"))
                candles = [Candle(**item) for item in cached]
                if candles:
                    validate_series(candles)
            else:
                candles = fetch_klines(client, symbol, start_ms, end_ms)
            if len(candles) < 105:
                captures.append(
                    {"symbol": symbol, "count": len(candles), "skipped": "INSUFFICIENT_HISTORY"}
                )
                continue
            serialized = [asdict(candle) for candle in candles]
            digest = canonical_sha256(serialized)
            _write_json(raw_path, serialized)
            captures.append({"symbol": symbol, "count": len(candles), "sha256": digest})
            mining = [item for item in candles if item.open_time_ms < continuous_start]
            continuous = [item for item in candles if item.open_time_ms >= continuous_start]
            if len(mining) >= 105:
                all_candidates.extend(mine_candidates(symbol, mining))
            continuous_serialized = [asdict(candle) for candle in continuous]
            _write_json(output / "continuous" / f"{symbol}.json", continuous_serialized)
            continuous_captures.append(
                {
                    "symbol": symbol,
                    "count": len(continuous),
                    "sha256": canonical_sha256(continuous_serialized),
                }
            )
            time.sleep(args.request_delay)
    quotas = {
        "UP_CANDIDATE": 60,
        "DOWN_CANDIDATE": 60,
        "SPIKE_CANDIDATE": 60,
        "CHOP_CANDIDATE": 60,
        "NO_TREND_CANDIDATE": 120,
    }
    selected = balanced_select(all_candidates, quotas)
    packets = [reviewer_packet(candidate) for candidate in selected]
    packets.extend(insufficient_packets(selected))
    _write_json(output / "review" / "reviewer-a.json", packets)
    _write_json(output / "review" / "reviewer-b.json", packets)
    _write_json(
        output / "manifest.json",
        {
            "schema_version": "t0-candidate-pool-v1",
            "generated_utc": datetime.now(UTC).isoformat(),
            "source": BINANCE_KLINES,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "captures": captures,
            "continuous_corpus": {
                "start_ms": continuous_start,
                "end_ms": end_ms,
                "used_for_candidate_mining": False,
                "captures": continuous_captures,
                "purpose": "Frozen prevalence and alerts-per-hour evaluation only",
            },
            "candidate_strata": dict(Counter(item.stratum for item in selected)),
            "candidate_count": len(packets),
            "derived_insufficient_count": len(packets) - len(selected),
            "symbols": symbols,
            "blind_packet_sha256": canonical_sha256(packets),
            "reviewer_packets_identical_at_creation": True,
            "notice": "Candidate strata are mining hints, not ground-truth labels.",
        },
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    collect_parser = subparsers.add_parser("collect")
    collect_parser.add_argument("--symbols", required=True)
    collect_parser.add_argument("--start", required=True, help="ISO-8601 with timezone")
    collect_parser.add_argument("--end", required=True, help="ISO-8601 with timezone")
    collect_parser.add_argument("--output", default=".t0-data")
    collect_parser.add_argument("--request-delay", type=float, default=0.05)
    audit_parser = subparsers.add_parser("audit")
    audit_parser.add_argument("--dataset-dir", required=True)
    audit_parser.add_argument("--reviewer-a", required=True)
    audit_parser.add_argument("--reviewer-b", required=True)
    audit_parser.add_argument("--output", required=True)
    supplement_parser = subparsers.add_parser("supplement")
    supplement_parser.add_argument("--dataset-dir", required=True)
    supplement_parser.add_argument("--up-count", type=int, default=80)
    supplement_parser.add_argument("--down-count", type=int, default=80)
    supplement_parser.add_argument("--name", default="supplement")
    supplement_parser.add_argument("--exclude-packet", action="append", default=[])
    supplement_parser.add_argument("--allow-shortfall", action="store_true")
    combined_parser = subparsers.add_parser("combine-audit")
    combined_parser.add_argument("--dataset-dir", required=True)
    combined_parser.add_argument("--packet", action="append", required=True)
    combined_parser.add_argument("--reviewer-a", action="append", required=True)
    combined_parser.add_argument("--reviewer-b", action="append", required=True)
    combined_parser.add_argument("--owner-references", required=True)
    combined_parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    if args.command == "collect":
        return collect(args)
    if args.command == "audit":
        return audit_command(args)
    if args.command == "supplement":
        return supplement_command(args)
    if args.command == "combine-audit":
        return combined_audit_command(args)
    raise AssertionError("unreachable")


if __name__ == "__main__":
    raise SystemExit(main())
