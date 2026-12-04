"""Pure, offline T2 calibration, scoring and causal replay primitives.

This module deliberately contains no runtime, Telegram or network integration.  A
production policy can only be emitted after frozen calibration and validation
evidence passes the approved targets; holdout data is audit-only.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType

from .trend_features import TrendDirection, TrendFeatureEvaluation, TrendWindowFeatures

COMPONENT_WEIGHTS: Mapping[str, float] = MappingProxyType(
    {
        "slope": 25.0,
        "efficiency": 20.0,
        "progressive": 15.0,
        "structure": 15.0,
        "return_vol": 10.0,
        "participation": 10.0,
        "execution": 5.0,
    }
)


class DatasetSplit(StrEnum):
    CALIBRATION = "calibration"
    VALIDATION = "validation"
    HOLDOUT = "holdout"
    CONTINUOUS = "continuous"


class TrendLabel(StrEnum):
    UP = "UP"
    DOWN = "DOWN"
    NONE = "NONE"


class TrendVeto(StrEnum):
    EXECUTION_UNAVAILABLE = "EXECUTION_UNAVAILABLE"
    EXECUTION_ANOMALY = "EXECUTION_ANOMALY"
    W10_CONFLICT = "W10_CONFLICT"
    SINGLE_CANDLE_DOMINANCE = "SINGLE_CANDLE_DOMINANCE"
    EXCESSIVE_PULLBACK = "EXCESSIVE_PULLBACK"
    REGRESSION_FIT = "REGRESSION_FIT"
    PARTICIPATION_UNAVAILABLE = "PARTICIPATION_UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class MarketBucket:
    liquidity: str
    volatility: str

    @property
    def key(self) -> str:
        return f"{self.liquidity}/{self.volatility}"


@dataclass(frozen=True, slots=True)
class BucketEvidence:
    split: DatasetSplit
    liquidity: float
    volatility: float


@dataclass(frozen=True, slots=True)
class FrozenBucketBoundaries:
    version: str
    liquidity_cuts: tuple[float, ...]
    volatility_cuts: tuple[float, ...]
    evidence_fingerprint: str

    def assign(self, *, liquidity: float, volatility: float) -> MarketBucket:
        if any(not math.isfinite(value) or value < 0 for value in (liquidity, volatility)):
            raise ValueError("bucket inputs must be finite and non-negative")
        return MarketBucket(
            f"L{bisect_right(self.liquidity_cuts, liquidity)}",
            f"V{bisect_right(self.volatility_cuts, volatility)}",
        )


def fit_bucket_boundaries(
    evidence: Sequence[BucketEvidence], *, version: str, quantiles: Sequence[float] = (1 / 3, 2 / 3)
) -> FrozenBucketBoundaries:
    if not version.strip() or not evidence:
        raise ValueError("version and bucket evidence are required")
    if any(item.split is not DatasetSplit.CALIBRATION for item in evidence):
        raise ValueError("bucket boundaries are calibration-only")
    if any(not 0 < value < 1 for value in quantiles) or tuple(quantiles) != tuple(
        sorted(set(quantiles))
    ):
        raise ValueError("quantiles must be unique, sorted and inside (0, 1)")
    liquidity = sorted(item.liquidity for item in evidence)
    volatility = sorted(item.volatility for item in evidence)
    if any(not math.isfinite(value) or value < 0 for value in liquidity + volatility):
        raise ValueError("bucket evidence must be finite and non-negative")
    cuts_l = tuple(_percentile(liquidity, value) for value in quantiles)
    cuts_v = tuple(_percentile(volatility, value) for value in quantiles)
    canonical = json.dumps(
        sorted((item.liquidity, item.volatility) for item in evidence),
        separators=(",", ":"),
        allow_nan=False,
    )
    return FrozenBucketBoundaries(
        version, cuts_l, cuts_v, hashlib.sha256(canonical.encode()).hexdigest()
    )


@dataclass(frozen=True, slots=True)
class CalibrationPoint:
    split: DatasetSplit
    bucket: MarketBucket
    feature: str
    value: float


@dataclass(frozen=True, slots=True)
class FrozenCdf:
    values: tuple[float, ...]

    def percentile(self, value: float) -> float:
        if not self.values or not math.isfinite(value):
            raise ValueError("CDF requires finite evidence")
        # Inclusive empirical CDF; naturally clamps below/above to 0/100.
        count = sum(item <= value for item in self.values)
        return 100.0 * count / len(self.values)


@dataclass(frozen=True, slots=True)
class FrozenCalibration:
    version: str
    dataset_fingerprint: str
    cdfs: Mapping[tuple[str, str], FrozenCdf]

    def map(self, bucket: MarketBucket, feature: str, value: float) -> float:
        try:
            cdf = self.cdfs[(bucket.key, feature)]
        except KeyError as exc:
            raise ValueError(f"missing frozen CDF: {bucket.key}/{feature}") from exc
        return cdf.percentile(value)


def fit_calibration(points: Sequence[CalibrationPoint], *, version: str) -> FrozenCalibration:
    """Fit empirical CDFs strictly from the calibration split."""

    if not version.strip() or not points:
        raise ValueError("version and calibration evidence are required")
    if any(point.split is not DatasetSplit.CALIBRATION for point in points):
        raise ValueError("validation/holdout/continuous data cannot fit a CDF")
    grouped: dict[tuple[str, str], list[float]] = {}
    canonical: list[tuple[str, str, float]] = []
    for point in points:
        if not point.feature or not math.isfinite(point.value):
            raise ValueError("feature values must be finite")
        key = (point.bucket.key, point.feature)
        grouped.setdefault(key, []).append(point.value)
        canonical.append((key[0], key[1], point.value))
    cdfs = {key: FrozenCdf(tuple(sorted(values))) for key, values in grouped.items()}
    payload = json.dumps(sorted(canonical), separators=(",", ":"), allow_nan=False)
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    return FrozenCalibration(
        version=version,
        dataset_fingerprint=fingerprint,
        cdfs=MappingProxyType(cdfs),
    )


@dataclass(frozen=True, slots=True)
class ExecutionSnapshot:
    spread_bps: float
    last_mark_bps: float
    age_ms: int


@dataclass(frozen=True, slots=True)
class VetoPolicy:
    max_single_candle_contribution: float
    max_pullback_ratio: float
    min_regression_fit: float
    max_spread_bps: float
    max_last_mark_bps: float
    max_execution_age_ms: int


@dataclass(frozen=True, slots=True)
class TrendComponents:
    slope: float
    efficiency: float
    progressive: float
    structure: float
    return_vol: float
    participation: float
    execution: float


@dataclass(frozen=True, slots=True)
class TrendScoreResult:
    direction: TrendDirection
    score: float
    components: TrendComponents | None
    vetoes: tuple[TrendVeto, ...]


def score_trend(
    features: TrendFeatureEvaluation,
    *,
    bucket: MarketBucket,
    calibration: FrozenCalibration,
    policy: VetoPolicy,
    execution: ExecutionSnapshot | None,
) -> TrendScoreResult:
    """Score one causal T1 snapshot; fail closed when a required gate is absent."""

    _validate_policy(policy)
    primary = features.window(5)
    confirmation = features.window(10)
    direction = primary.direction
    vetoes: list[TrendVeto] = []
    if direction is TrendDirection.NEUTRAL or (
        confirmation.direction not in (direction, TrendDirection.NEUTRAL)
    ):
        vetoes.append(TrendVeto.W10_CONFLICT)
    if primary.r_squared < policy.min_regression_fit:
        vetoes.append(TrendVeto.REGRESSION_FIT)
    if float(primary.single_candle_contribution) > policy.max_single_candle_contribution:
        vetoes.append(TrendVeto.SINGLE_CANDLE_DOMINANCE)
    if float(primary.pullback_ratio) > policy.max_pullback_ratio:
        vetoes.append(TrendVeto.EXCESSIVE_PULLBACK)
    execution_score = _execution_score(execution, policy, vetoes)
    if vetoes:
        return TrendScoreResult(direction, 0.0, None, tuple(dict.fromkeys(vetoes)))

    slope = _weighted_horizon_feature(features, calibration, bucket, "slope_strength")
    return_vol = _weighted_horizon_feature(features, calibration, bucket, "return_vol_strength")
    fit_modifier = primary.r_squared
    efficiency = 100.0 * float(primary.directional_efficiency)
    progressive = 100.0 * float(primary.progressive_close_ratio)
    structure = 100.0 * float(primary.structure)
    participation_raw = _participation(primary)
    if participation_raw is None:
        return TrendScoreResult(direction, 0.0, None, (TrendVeto.PARTICIPATION_UNAVAILABLE,))
    participation = calibration.map(bucket, "participation", participation_raw)
    components = TrendComponents(
        slope=slope * fit_modifier,
        efficiency=efficiency,
        progressive=progressive,
        structure=structure,
        return_vol=return_vol,
        participation=participation,
        execution=execution_score,
    )
    score = sum(
        getattr(components, name) * weight / 100.0 for name, weight in COMPONENT_WEIGHTS.items()
    )
    return TrendScoreResult(direction, max(0.0, min(100.0, score)), components, ())


def _weighted_horizon_feature(
    features: TrendFeatureEvaluation,
    calibration: FrozenCalibration,
    bucket: MarketBucket,
    feature: str,
) -> float:
    primary_direction = features.window(5).direction
    return sum(
        weight * calibration.map(bucket, feature, getattr(window, feature))
        for minutes, weight in ((5, 0.6), (10, 0.3), (15, 0.1))
        if (window := features.window(minutes)).direction is primary_direction
    )


def _participation(window: TrendWindowFeatures) -> float | None:
    values = [float(value) for value in (window.rvol, window.activity_ratio) if value is not None]
    if not values:
        return None
    if any(not math.isfinite(value) or value < 0 for value in values):
        return None
    return statistics.fmean(values)


def _validate_policy(policy: VetoPolicy) -> None:
    floats = (
        policy.max_single_candle_contribution,
        policy.max_pullback_ratio,
        policy.min_regression_fit,
        policy.max_spread_bps,
        policy.max_last_mark_bps,
    )
    if (
        any(not math.isfinite(value) or value < 0 for value in floats)
        or policy.max_spread_bps == 0
        or policy.max_last_mark_bps == 0
        or policy.max_execution_age_ms <= 0
        or not 0 <= policy.min_regression_fit <= 1
    ):
        raise ValueError("veto policy must contain finite, valid limits")


def _execution_score(
    snapshot: ExecutionSnapshot | None, policy: VetoPolicy, vetoes: list[TrendVeto]
) -> float:
    if snapshot is None:
        vetoes.append(TrendVeto.EXECUTION_UNAVAILABLE)
        return 0.0
    values = (snapshot.spread_bps, snapshot.last_mark_bps)
    if (
        any(not math.isfinite(value) or value < 0 for value in values)
        or snapshot.age_ms < 0
        or snapshot.spread_bps > policy.max_spread_bps
        or snapshot.last_mark_bps > policy.max_last_mark_bps
        or snapshot.age_ms > policy.max_execution_age_ms
    ):
        vetoes.append(TrendVeto.EXECUTION_ANOMALY)
        return 0.0
    ratios = (
        snapshot.spread_bps / policy.max_spread_bps,
        snapshot.last_mark_bps / policy.max_last_mark_bps,
        snapshot.age_ms / policy.max_execution_age_ms,
    )
    return 100.0 * max(0.0, 1.0 - max(ratios))


@dataclass(frozen=True, slots=True)
class ScoredCase:
    case_id: str
    split: DatasetSplit
    label: TrendLabel
    score: float
    predicted_direction: TrendDirection
    confirmable_ms: int | None = None
    alert_ms: int | None = None
    spike: bool = False


@dataclass(frozen=True, slots=True)
class ThresholdMetrics:
    threshold: float
    tp: int
    fp: int
    tn: int
    fn: int
    precision: float
    recall: float
    false_positive_rate: float
    up_precision: float
    down_precision: float
    spike_rejection: float
    median_delay_minutes: float | None
    p90_delay_minutes: float | None


def evaluate_threshold(cases: Sequence[ScoredCase], threshold: float) -> ThresholdMetrics:
    if not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError("threshold must be within [0, 100]")
    _validate_cases(cases)
    tp = fp = tn = fn = 0
    delays: list[float] = []
    directional: dict[TrendLabel, list[int]] = {
        TrendLabel.UP: [0, 0],
        TrendLabel.DOWN: [0, 0],
    }
    rejected_spikes = total_spikes = 0
    for case in cases:
        predicted = (
            case.score >= threshold and case.predicted_direction is not TrendDirection.NEUTRAL
        )
        positive = case.label is not TrendLabel.NONE
        predicted_label = (
            TrendLabel(case.predicted_direction.value)
            if predicted and case.predicted_direction is not TrendDirection.NEUTRAL
            else TrendLabel.NONE
        )
        correct = predicted and positive and predicted_label is case.label
        if predicted_label is not TrendLabel.NONE:
            directional[predicted_label][1] += 1
            if correct:
                directional[predicted_label][0] += 1
        if correct:
            tp += 1
            if case.confirmable_ms is not None and case.alert_ms is not None:
                if case.alert_ms < case.confirmable_ms:
                    raise ValueError("causal replay cannot alert before confirmable time")
                delays.append((case.alert_ms - case.confirmable_ms) / 60_000)
        elif predicted and positive:
            # A wrong-direction alert is both a false positive prediction and a
            # false negative for the true class.
            fp += 1
            fn += 1
        elif predicted:
            fp += 1
        elif positive:
            fn += 1
        else:
            tn += 1
        if case.spike:
            total_spikes += 1
            rejected_spikes += not predicted
    precision = _ratio(tp, tp + fp)
    return ThresholdMetrics(
        threshold=threshold,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        precision=precision,
        recall=_ratio(tp, tp + fn),
        false_positive_rate=_ratio(fp, fp + tn),
        up_precision=_ratio(*directional[TrendLabel.UP]),
        down_precision=_ratio(*directional[TrendLabel.DOWN]),
        spike_rejection=_ratio(rejected_spikes, total_spikes),
        median_delay_minutes=statistics.median(delays) if delays else None,
        p90_delay_minutes=_percentile(delays, 0.9) if delays else None,
    )


def _validate_cases(cases: Sequence[ScoredCase]) -> None:
    identifiers = [case.case_id for case in cases]
    if any(not value for value in identifiers) or len(identifiers) != len(set(identifiers)):
        raise ValueError("case IDs must be non-empty and unique")
    for case in cases:
        if not math.isfinite(case.score) or not 0 <= case.score <= 100:
            raise ValueError("case scores must be finite and within [0, 100]")
        if case.confirmable_ms is not None and case.confirmable_ms < 0:
            raise ValueError("confirmable timestamp cannot be negative")
        if case.alert_ms is not None and case.alert_ms < 0:
            raise ValueError("alert timestamp cannot be negative")


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _percentile(values: Sequence[float], quantile: float) -> float:
    ordered = sorted(values)
    index = math.ceil(quantile * len(ordered)) - 1
    return ordered[max(0, index)]


@dataclass(frozen=True, slots=True)
class ThresholdDecision:
    production_ready: bool
    threshold: float | None
    metrics: ThresholdMetrics | None
    sensitivity: Mapping[int, ThresholdMetrics]
    reason: str


def select_threshold(
    validation_cases: Sequence[ScoredCase],
    candidates: Iterable[float],
    *,
    precision_floor: float = 0.80,
    direction_floor: float = 0.75,
    spike_rejection_floor: float = 0.90,
    max_p90_delay_minutes: float = 5.0,
) -> ThresholdDecision:
    if any(case.split is not DatasetSplit.VALIDATION for case in validation_cases):
        raise ValueError("threshold selection is validation-only")
    metrics = [evaluate_threshold(validation_cases, value) for value in candidates]
    eligible = [
        item
        for item in metrics
        if item.precision >= precision_floor
        and item.up_precision >= direction_floor
        and item.down_precision >= direction_floor
        and item.spike_rejection >= spike_rejection_floor
        and item.p90_delay_minutes is not None
        and item.p90_delay_minutes <= max_p90_delay_minutes
    ]
    if not eligible:
        return ThresholdDecision(False, None, None, {}, "NO_GO_TARGETS_NOT_MET")
    # Approved lexicographic policy: precision floor, then delay, then recall.
    selected = min(eligible, key=lambda item: (item.p90_delay_minutes or math.inf, -item.recall))
    sensitivity = {
        offset: evaluate_threshold(validation_cases, max(0, min(100, selected.threshold + offset)))
        for offset in (-5, 0, 5)
    }
    return ThresholdDecision(True, selected.threshold, selected, sensitivity, "GO_VALIDATION")


def audit_holdout_once(cases: Sequence[ScoredCase], *, threshold: float) -> ThresholdMetrics:
    """Evaluate a frozen threshold; this API performs no search or mutation."""

    if any(case.split is not DatasetSplit.HOLDOUT for case in cases):
        raise ValueError("holdout audit accepts holdout rows only")
    return evaluate_threshold(cases, threshold)


def bootstrap_precision_interval(
    cases: Sequence[ScoredCase], *, threshold: float, iterations: int = 1000, seed: int = 0
) -> tuple[float, float]:
    if not cases or iterations < 100:
        raise ValueError("bootstrap requires cases and at least 100 iterations")
    rng = random.Random(seed)
    estimates = []
    for _ in range(iterations):
        sample = [
            replace(rng.choice(cases), case_id=f"bootstrap-{index}") for index in range(len(cases))
        ]
        estimates.append(evaluate_threshold(sample, threshold).precision)
    return _percentile(estimates, 0.025), _percentile(estimates, 0.975)


@dataclass(frozen=True, slots=True)
class ReplayObservation:
    case_id: str
    split: DatasetSplit
    label: TrendLabel
    evaluation_ms: int
    latest_source_ms: int
    confirmable_ms: int | None
    score: float
    direction: TrendDirection
    spike: bool = False


def causal_replay(
    observations: Sequence[ReplayObservation], *, threshold: float
) -> tuple[ScoredCase, ...]:
    """Reduce ordered snapshots to the first causal alert for each labeled interval."""

    if not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError("threshold must be finite and within [0, 100]")
    grouped: dict[str, list[ReplayObservation]] = {}
    for item in observations:
        if (
            not item.case_id
            or item.evaluation_ms < 0
            or item.latest_source_ms < 0
            or item.latest_source_ms > item.evaluation_ms
        ):
            raise ValueError("look-ahead source detected")
        if not math.isfinite(item.score) or not 0 <= item.score <= 100:
            raise ValueError("replay score must be finite and within [0, 100]")
        grouped.setdefault(item.case_id, []).append(item)
    results = []
    for case_id, series in grouped.items():
        ordered = sorted(series, key=lambda item: item.evaluation_ms)
        if (
            len({(item.split, item.label, item.confirmable_ms, item.spike) for item in ordered})
            != 1
        ):
            raise ValueError("replay case provenance changed within an interval")
        alert = next(
            (
                item
                for item in ordered
                if item.score >= threshold and item.direction is not TrendDirection.NEUTRAL
            ),
            None,
        )
        final = alert or ordered[-1]
        results.append(
            ScoredCase(
                case_id,
                final.split,
                final.label,
                final.score if alert else 0.0,
                final.direction,
                final.confirmable_ms,
                final.evaluation_ms if alert else None,
                final.spike,
            )
        )
    return tuple(results)
