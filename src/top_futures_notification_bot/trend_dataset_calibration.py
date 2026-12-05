"""Prepare a validated T2 calibration draft from a completed T2.1 capture."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

from .trend_calibration import (
    BucketEvidence,
    CalibrationPoint,
    DatasetSplit,
    FrozenBucketBoundaries,
    FrozenCalibration,
    fit_bucket_boundaries,
    fit_calibration,
)
from .trend_features import TrendCandle, TrendFeatureEvaluation, evaluate_trend_features


@dataclass(frozen=True, slots=True)
class DatasetValidation:
    valid: bool
    reasons: tuple[str, ...]
    cycles: int
    symbols: int
    execution_rows: int
    candle_rows: int
    rejections: int
    start_cutoff_ms: int | None
    end_cutoff_ms: int | None


@dataclass(frozen=True, slots=True)
class PreparedSnapshot:
    symbol: str
    evaluation_time_ms: int
    candle_cutoff_time_ms: int
    split: DatasetSplit
    liquidity: float
    volatility: float
    execution_spread_bps: float
    execution_last_mark_bps: float
    execution_age_ms: int
    features: TrendFeatureEvaluation


@dataclass(frozen=True, slots=True)
class PreparationResult:
    validation: DatasetValidation
    snapshots: tuple[PreparedSnapshot, ...]
    boundaries: FrozenBucketBoundaries | None
    calibration: FrozenCalibration | None
    production_decision: str
    blocker: str


def prepare_dataset(run_directory: Path) -> PreparationResult:
    root = run_directory.resolve()
    manifest = _load_object(root / "manifest.json")
    candle_rows = _load_jsonl(root / "candles.jsonl")
    execution_rows = _load_jsonl(root / "execution.jsonl")
    validation = validate_capture(root, manifest, candle_rows, execution_rows)
    if not validation.valid:
        return PreparationResult(validation, (), None, None, "NO_GO", "INVALID_DATASET")

    cutoffs = sorted(
        {strict_int(row.get("candle_cutoff_time_ms"), "candle cutoff") for row in execution_rows}
    )
    historical = manifest.get("acquisition_mode") == "HISTORICAL_REST_REPLAY"
    split_by_cutoff = temporal_splits(cutoffs, purge_cycles=90 if historical else 0)
    candles_by_symbol: dict[str, list[TrendCandle]] = defaultdict(list)
    price_strings: dict[str, list[str]] = defaultdict(list)
    for row in candle_rows:
        symbol = strict_string(row.get("symbol"), "candle symbol")
        price_strings[symbol].extend(str(row[key]) for key in ("open", "high", "low", "close"))
        candles_by_symbol[symbol].append(_trend_candle(row))
    for rows in candles_by_symbol.values():
        rows.sort(key=lambda item: item.open_time_ms)
    candle_index_by_symbol = {
        symbol: {candle.close_time_ms: index for index, candle in enumerate(rows)}
        for symbol, rows in candles_by_symbol.items()
    }
    tick_size_by_symbol = {
        symbol: observed_decimal_quantum(values) for symbol, values in price_strings.items()
    }

    snapshots: list[PreparedSnapshot] = []
    bucket_evidence: list[BucketEvidence] = []
    for row in execution_rows:
        symbol = strict_string(row.get("symbol"), "execution symbol")
        cutoff = strict_int(row.get("candle_cutoff_time_ms"), "candle cutoff")
        if cutoff not in split_by_cutoff:
            continue
        if historical and (cutoff - cutoffs[0]) // 60_000 % 5:
            continue
        evaluation = strict_int(row.get("evaluation_time_ms"), "evaluation time")
        split = split_by_cutoff[cutoff]
        final_index = candle_index_by_symbol[symbol].get(cutoff - 1)
        if final_index is None:
            raise ValueError("execution cutoff has no matching closed candle")
        eligible = candles_by_symbol[symbol][max(0, final_index - 74) : final_index + 1]
        tick_size = tick_size_by_symbol[symbol]
        features = evaluate_trend_features(
            eligible, evaluation_time_ms=evaluation, tick_size=tick_size
        )
        liquidity = finite_float(row.get("top_book_notional"), "top book notional")
        volatility = features.raw_sigma_1m
        age = max(
            strict_int(row.get("book_age_ms"), "book age"),
            strict_int(row.get("premium_age_ms"), "premium age"),
        )
        snapshots.append(
            PreparedSnapshot(
                symbol=symbol,
                evaluation_time_ms=evaluation,
                candle_cutoff_time_ms=cutoff,
                split=split,
                liquidity=liquidity,
                volatility=volatility,
                execution_spread_bps=finite_float(row.get("spread_bps"), "spread"),
                execution_last_mark_bps=finite_float(row.get("last_mark_bps"), "last mark"),
                execution_age_ms=age,
                features=features,
            )
        )
        if split is DatasetSplit.CALIBRATION:
            bucket_evidence.append(BucketEvidence(split, liquidity, volatility))

    boundaries = fit_bucket_boundaries(bucket_evidence, version="t2.2-buckets-v1")
    points: list[CalibrationPoint] = []
    for snapshot in snapshots:
        if snapshot.split is not DatasetSplit.CALIBRATION:
            continue
        bucket = boundaries.assign(liquidity=snapshot.liquidity, volatility=snapshot.volatility)
        for window in snapshot.features.windows:
            points.append(
                CalibrationPoint(snapshot.split, bucket, "slope_strength", window.slope_strength)
            )
            points.append(
                CalibrationPoint(
                    snapshot.split, bucket, "return_vol_strength", window.return_vol_strength
                )
            )
        primary = snapshot.features.window(5)
        participation_values = [
            float(value) for value in (primary.rvol, primary.activity_ratio) if value is not None
        ]
        if participation_values:
            points.append(
                CalibrationPoint(
                    snapshot.split,
                    bucket,
                    "participation",
                    sum(participation_values) / len(participation_values),
                )
            )
    calibration = fit_calibration(points, version="t2.2-cdf-v1")
    # The capture is intentionally unlabeled. Threshold search and production
    # policy emission are forbidden until reviewed labels are joined causally.
    return PreparationResult(
        validation,
        tuple(snapshots),
        boundaries,
        calibration,
        "NO_GO",
        "MISSING_REVIEWED_LABELS_FOR_THRESHOLD_AND_HOLDOUT",
    )


def validate_capture(
    root: Path,
    manifest: Mapping[str, Any],
    candles: Sequence[Mapping[str, Any]],
    execution: Sequence[Mapping[str, Any]],
) -> DatasetValidation:
    reasons: list[str] = []
    if manifest.get("status") != "COMPLETE":
        reasons.append("MANIFEST_NOT_COMPLETE")
    files = manifest.get("files")
    if not isinstance(files, Mapping):
        reasons.append("MANIFEST_FILES_INVALID")
    else:
        for name in ("candles.jsonl", "execution.jsonl", "errors.jsonl"):
            entry = files.get(name)
            if not isinstance(entry, Mapping) or entry.get("sha256") != sha256_file(root / name):
                reasons.append(f"HASH_MISMATCH:{name}")
    symbols_raw = manifest.get("symbols")
    symbols = tuple(symbols_raw) if isinstance(symbols_raw, list) else ()
    plan = manifest.get("plan")
    planned_symbols = 20
    if isinstance(plan, Mapping):
        planned_symbols = strict_int(plan.get("symbol_count"), "plan symbol count")
    if len(symbols) != planned_symbols or len(set(symbols)) != planned_symbols:
        reasons.append("SYMBOL_COVERAGE_MISMATCH")
    counts = manifest.get("counts")
    if not isinstance(counts, Mapping):
        reasons.append("MANIFEST_COUNTS_INVALID")
        expected_cycles = expected_execution = rejections = -1
    else:
        expected_cycles = strict_int(counts.get("cycles"), "manifest cycles")
        expected_execution = strict_int(counts.get("execution"), "manifest execution")
        rejections = strict_int(counts.get("rejections"), "manifest rejections")
    planned_cycles = 360
    if isinstance(plan, Mapping):
        duration = strict_int(plan.get("duration_seconds"), "plan duration")
        interval = strict_int(plan.get("interval_seconds"), "plan interval")
        if duration % interval:
            reasons.append("PLAN_DURATION_NOT_DIVISIBLE")
        else:
            planned_cycles = duration // interval
    if expected_cycles != planned_cycles:
        reasons.append("CYCLE_COUNT_MISMATCH")
    if expected_execution != len(execution) or len(execution) != len(symbols) * planned_cycles:
        reasons.append("EXECUTION_COUNT_INVALID")
    if rejections != 0:
        reasons.append("REJECTIONS_PRESENT")
    cutoffs = sorted(
        {strict_int(row.get("candle_cutoff_time_ms"), "candle cutoff") for row in execution}
    )
    if len(cutoffs) != planned_cycles or any(b - a != 60_000 for a, b in pairwise(cutoffs)):
        reasons.append("CANDLE_CUTOFF_NOT_CONTIGUOUS")
    per_symbol: dict[str, int] = defaultdict(int)
    identities: set[tuple[str, int]] = set()
    for row in execution:
        symbol = strict_string(row.get("symbol"), "execution symbol")
        cutoff = strict_int(row.get("candle_cutoff_time_ms"), "candle cutoff")
        identity = (symbol, cutoff)
        if identity in identities:
            reasons.append("DUPLICATE_EXECUTION_IDENTITY")
            break
        identities.add(identity)
        per_symbol[symbol] += 1
    if set(per_symbol) != set(symbols) or any(
        value != planned_cycles for value in per_symbol.values()
    ):
        reasons.append("PER_SYMBOL_EXECUTION_COVERAGE_INVALID")
    candle_opens: dict[str, list[int]] = defaultdict(list)
    candle_identities: set[tuple[str, int]] = set()
    for row in candles:
        symbol = strict_string(row.get("symbol"), "candle symbol")
        open_time = strict_int(row.get("open_time_ms"), "candle open time")
        identity = (symbol, open_time)
        if identity in candle_identities:
            reasons.append("DUPLICATE_CANDLE_IDENTITY")
            break
        candle_identities.add(identity)
        candle_opens[symbol].append(open_time)
    if set(candle_opens) != set(symbols):
        reasons.append("CANDLE_SYMBOL_COVERAGE_INVALID")
    for opens in candle_opens.values():
        ordered = sorted(opens)
        if len(ordered) != planned_cycles + 74 or any(
            b - a != 60_000 for a, b in pairwise(ordered)
        ):
            reasons.append("PER_SYMBOL_CANDLE_COVERAGE_INVALID")
            break
    return DatasetValidation(
        valid=not reasons,
        reasons=tuple(dict.fromkeys(reasons)),
        cycles=expected_cycles,
        symbols=len(symbols),
        execution_rows=len(execution),
        candle_rows=len(candles),
        rejections=rejections,
        start_cutoff_ms=cutoffs[0] if cutoffs else None,
        end_cutoff_ms=cutoffs[-1] if cutoffs else None,
    )


def temporal_splits(
    cutoffs: Sequence[int], *, purge_cycles: int = 0
) -> Mapping[int, DatasetSplit]:
    if len(cutoffs) < 360 or len(set(cutoffs)) != len(cutoffs):
        raise ValueError("temporal split requires at least 360 unique cycles")
    if purge_cycles < 0 or len(cutoffs) <= purge_cycles * 2:
        raise ValueError("invalid temporal purge")
    ordered = sorted(cutoffs)
    usable = len(ordered) - purge_cycles * 2
    calibration_count = int(usable * 0.60)
    validation_count = int(usable * 0.20)
    first_gap = calibration_count
    validation_start = first_gap + purge_cycles
    second_gap = validation_start + validation_count
    holdout_start = second_gap + purge_cycles
    result: dict[int, DatasetSplit] = {}
    for index, cutoff in enumerate(ordered):
        if index < first_gap:
            result[cutoff] = DatasetSplit.CALIBRATION
        elif validation_start <= index < second_gap:
            result[cutoff] = DatasetSplit.VALIDATION
        elif index >= holdout_start:
            result[cutoff] = DatasetSplit.HOLDOUT
    return result


def write_preparation_artifacts(result: PreparationResult, output: Path) -> Path:
    target = output.resolve()
    target.mkdir(parents=True, exist_ok=False)
    validation_payload = asdict(result.validation)
    (target / "validation-report.json").write_text(
        canonical_json(validation_payload) + "\n", encoding="utf-8"
    )
    split_counts = {
        split.value: 0 for split in DatasetSplit if split is not DatasetSplit.CONTINUOUS
    }
    with (target / "feature-snapshots.jsonl").open("x", encoding="utf-8", newline="\n") as handle:
        for snapshot in result.snapshots:
            split_counts[snapshot.split.value] += 1
            handle.write(canonical_json(snapshot_to_dict(snapshot)) + "\n")
    draft = {
        "schema_version": "trend-t2-calibration-draft-v1",
        "production_decision": result.production_decision,
        "blocker": result.blocker,
        "tick_size_source": "OBSERVED_DECIMAL_QUANTUM_NOT_EXCHANGE_FILTER",
        "split_counts": split_counts,
        "bucket_boundaries": boundaries_to_dict(result.boundaries),
        "calibration": calibration_to_dict(result.calibration),
        "threshold": None,
        "veto_policy": None,
        "holdout_metrics": None,
    }
    draft_path = target / "calibration-draft.json"
    draft_path.write_text(canonical_json(draft) + "\n", encoding="utf-8")
    return draft_path


def snapshot_to_dict(snapshot: PreparedSnapshot) -> Mapping[str, Any]:
    return {
        "symbol": snapshot.symbol,
        "evaluation_time_ms": snapshot.evaluation_time_ms,
        "candle_cutoff_time_ms": snapshot.candle_cutoff_time_ms,
        "split": snapshot.split.value,
        "liquidity": snapshot.liquidity,
        "volatility": snapshot.volatility,
        "execution": {
            "spread_bps": snapshot.execution_spread_bps,
            "last_mark_bps": snapshot.execution_last_mark_bps,
            "age_ms": snapshot.execution_age_ms,
        },
        "features": {
            "raw_sigma_1m": snapshot.features.raw_sigma_1m,
            "windows": [
                {
                    "minutes": window.minutes,
                    "direction": window.direction.value,
                    "slope_strength": window.slope_strength,
                    "return_vol_strength": window.return_vol_strength,
                    "r_squared": window.r_squared,
                    "efficiency": str(window.directional_efficiency),
                    "progressive": str(window.progressive_close_ratio),
                    "structure": str(window.structure),
                    "pullback": str(window.pullback_ratio),
                    "single_candle_contribution": str(window.single_candle_contribution),
                    "rvol": None if window.rvol is None else str(window.rvol),
                    "activity_ratio": (
                        None if window.activity_ratio is None else str(window.activity_ratio)
                    ),
                }
                for window in snapshot.features.windows
            ],
        },
    }


def boundaries_to_dict(value: FrozenBucketBoundaries | None) -> Mapping[str, Any] | None:
    if value is None:
        return None
    return {
        "version": value.version,
        "liquidity_cuts": list(value.liquidity_cuts),
        "volatility_cuts": list(value.volatility_cuts),
        "evidence_fingerprint": value.evidence_fingerprint,
    }


def calibration_to_dict(value: FrozenCalibration | None) -> Mapping[str, Any] | None:
    if value is None:
        return None
    return {
        "version": value.version,
        "dataset_fingerprint": value.dataset_fingerprint,
        "cdfs": {
            f"{bucket}|{feature}": list(cdf.values)
            for (bucket, feature), cdf in sorted(value.cdfs.items())
        },
    }


def observed_decimal_quantum(values: Sequence[str]) -> Decimal:
    if not values:
        raise ValueError("price values are required")
    exponents: list[int] = []
    for raw in values:
        try:
            value = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("invalid observed price") from exc
        if not value.is_finite() or value <= 0:
            raise ValueError("observed prices must be finite and positive")
        exponents.append(cast(int, value.as_tuple().exponent))
    return Decimal(1).scaleb(min(exponents))


def _trend_candle(row: Mapping[str, Any]) -> TrendCandle:
    symbol = strict_string(row.get("symbol"), "candle symbol")
    close_time = strict_int(row.get("close_time_ms"), "close time")
    return TrendCandle(
        symbol=symbol,
        open_time_ms=strict_int(row.get("open_time_ms"), "open time"),
        close_time_ms=close_time,
        open=finite_decimal(row.get("open"), "open"),
        high=finite_decimal(row.get("high"), "high"),
        low=finite_decimal(row.get("low"), "low"),
        close=finite_decimal(row.get("close"), "close"),
        quote_volume=finite_decimal(row.get("quote_volume"), "quote volume", allow_zero=True),
        trade_count=strict_int(row.get("trade_count"), "trade count"),
        is_closed=True,
        source_event_time_ms=close_time,
    )


def _load_object(path: Path) -> Mapping[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain an object")
    return payload


def _load_jsonl(path: Path) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError(f"{path.name}:{number} must contain an object")
            rows.append(payload)
    return rows


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return int(value)


def strict_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def finite_decimal(value: Any, name: str, *, allow_zero: bool = False) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be decimal") from exc
    if not parsed.is_finite() or (parsed < 0 if allow_zero else parsed <= 0):
        raise ValueError(f"{name} is outside its domain")
    return parsed


def finite_float(value: Any, name: str) -> float:
    parsed = float(finite_decimal(value, name, allow_zero=True))
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be finite")
    return parsed


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
