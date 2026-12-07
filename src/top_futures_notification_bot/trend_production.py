"""Frozen, artifact-driven evaluator for production short-term trend alerts."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from .trend_calibration import TrendComponents, TrendScoreResult
from .trend_features import (
    TrendCandle,
    TrendDirection,
    TrendFeatureEvaluation,
    _window_features,
    evaluate_trend_features,
)
from .trend_queue import TrendCandidate
from .trend_runtime import TrendEvaluation
from .trend_state import TrendEvidence, TrendLifecyclePolicy
from .trend_verifier import TrendExecutionEvidence


@dataclass(frozen=True, slots=True)
class FrozenTrendDetector:
    return_vol_strength: float
    min_abs_return_5m: float
    min_abs_return_10m: float
    min_abs_return_15m: float
    directional_efficiency: float
    progressive_close_ratio: float
    regression_fit: float
    structure: float
    max_pullback_ratio: float
    max_single_candle_contribution: float
    max_spread_bps: float
    max_last_mark_bps: float
    max_execution_age_ms: int
    min_top_book_notional: float


@dataclass(frozen=True, slots=True)
class FrozenTrendArtifact:
    sha256: str
    lifecycle: TrendLifecyclePolicy
    detector: FrozenTrendDetector


def load_frozen_trend_artifact(path: str, expected_sha256: str) -> FrozenTrendArtifact:
    try:
        payload = Path(path).read_bytes()
    except OSError as exc:
        raise ValueError("trend artifact is unavailable") from exc
    try:
        document: Any = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("trend artifact is not valid JSON") from exc
    actual = trend_artifact_sha256(document)
    if actual.lower() != expected_sha256.lower():
        raise ValueError("trend artifact hash mismatch")
    if (
        not isinstance(document, dict)
        or document.get("schema_version")
        not in {"trend-production-policy-v1", "trend-production-policy-v2"}
        or document.get("production_decision") != "GO"
        or document.get("approval_basis") != "owner-acceptance-baseline-v2"
    ):
        raise ValueError("trend artifact is not production-approved")
    lifecycle_raw = document.get("lifecycle")
    detector_raw = document.get("detector")
    if not isinstance(lifecycle_raw, dict) or not isinstance(detector_raw, dict):
        raise ValueError("trend artifact contract is incomplete")
    try:
        lifecycle = TrendLifecyclePolicy(
            confirmation_evaluations=_integer(lifecycle_raw, "confirmation_evaluations"),
            acceleration_evaluations=_integer(lifecycle_raw, "acceleration_evaluations"),
            weakening_evaluations=_integer(lifecycle_raw, "weakening_evaluations"),
            ending_evaluations=_integer(lifecycle_raw, "ending_evaluations"),
            rearm_evaluations=_integer(lifecycle_raw, "rearm_evaluations"),
            score_threshold=_number(lifecycle_raw, "score_threshold"),
            acceleration_threshold=_number(lifecycle_raw, "acceleration_threshold"),
            weakening_threshold=_number(lifecycle_raw, "weakening_threshold"),
        )
        detector = FrozenTrendDetector(
            return_vol_strength=_number(detector_raw, "return_vol_strength"),
            min_abs_return_5m=_optional_number(detector_raw, "min_abs_return_5m"),
            min_abs_return_10m=_optional_number(detector_raw, "min_abs_return_10m"),
            min_abs_return_15m=_optional_number(detector_raw, "min_abs_return_15m"),
            directional_efficiency=_ratio(detector_raw, "directional_efficiency"),
            progressive_close_ratio=_ratio(detector_raw, "progressive_close_ratio"),
            regression_fit=_ratio(detector_raw, "regression_fit"),
            structure=_ratio(detector_raw, "structure"),
            max_pullback_ratio=_number(detector_raw, "max_pullback_ratio"),
            max_single_candle_contribution=_number(
                detector_raw, "max_single_candle_contribution"
            ),
            max_spread_bps=_number(detector_raw, "max_spread_bps"),
            max_last_mark_bps=_number(detector_raw, "max_last_mark_bps"),
            max_execution_age_ms=_integer(detector_raw, "max_execution_age_ms"),
            min_top_book_notional=_number(detector_raw, "min_top_book_notional"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("trend artifact contains invalid policy values") from exc
    lifecycle.validate()
    if any(
        not math.isfinite(value) or value < 0
        for value in (
            detector.return_vol_strength,
            detector.min_abs_return_5m,
            detector.min_abs_return_10m,
            detector.min_abs_return_15m,
            detector.max_pullback_ratio,
            detector.max_single_candle_contribution,
            detector.max_spread_bps,
            detector.max_last_mark_bps,
            detector.min_top_book_notional,
        )
    ) or detector.max_execution_age_ms <= 0:
        raise ValueError("trend detector limits are invalid")
    return FrozenTrendArtifact(actual, lifecycle, detector)


def trend_artifact_sha256(document: Any) -> str:
    """Return a platform-independent digest of the parsed JSON contract."""

    try:
        canonical = json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("trend artifact cannot be canonicalized") from exc
    return hashlib.sha256(canonical).hexdigest()


def _integer(source: dict[str, Any], name: str) -> int:
    value = source[name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(name)
    return int(value)


def _number(source: dict[str, Any], name: str) -> float:
    value = source[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(name)
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(name)
    return result


def _optional_number(source: dict[str, Any], name: str) -> float:
    return 0.0 if name not in source else _number(source, name)


def _ratio(source: dict[str, Any], name: str) -> float:
    value = _number(source, name)
    if not 0 <= value <= 1:
        raise ValueError(name)
    return value


class FrozenTrendEvaluator:
    """Evaluate only closed causal windows using the authenticated policy."""

    def __init__(
        self,
        artifact: FrozenTrendArtifact,
        *,
        tick_sizes: dict[str, Decimal],
    ) -> None:
        self.artifact = artifact
        self._tick_sizes = tick_sizes

    def __call__(
        self, candles: tuple[TrendCandle, ...], generation: int
    ) -> TrendEvaluation | None:
        if not candles:
            return None
        tick_size = self._tick_sizes.get(candles[-1].symbol)
        if tick_size is None:
            return None
        features = evaluate_trend_features(
            candles,
            evaluation_time_ms=candles[-1].close_time_ms + 1,
            tick_size=tick_size,
        )
        score = self.score(features, None)
        if score.direction is TrendDirection.NEUTRAL or score.vetoes:
            return None
        last = candles[-1]
        candidate = TrendCandidate(
            symbol=last.symbol,
            direction=score.direction,
            evaluation_time_ms=features.evaluation_time_ms,
            generation=generation,
            score=score.score,
            policy_hash=self.artifact.sha256,
            final_open_time_ms=last.open_time_ms,
            candle_close_time_ms=last.close_time_ms,
        )
        return TrendEvaluation(
            candidate,
            TrendEvidence(
                score.direction,
                score.score,
                generation,
                passes_structure=score.score >= self.artifact.lifecycle.score_threshold,
            ),
        )

    def score(
        self,
        features: TrendFeatureEvaluation,
        execution: TrendExecutionEvidence | None,
    ) -> TrendScoreResult:
        direct = self._score_windows(features, execution)
        if direct.score >= self.artifact.lifecycle.score_threshold:
            return direct
        policy = self.artifact.detector
        candles = features.closed_candles
        tick_size = features.tick_size
        if not policy.min_abs_return_15m or len(candles) != 75 or tick_size is None:
            return direct
        direction = features.window(15).direction
        if direction is TrendDirection.NEUTRAL or features.window(10).direction is not direction:
            return direct
        baseline = candles[:57]
        for delay in (2, 3):
            anchor = candles[:-delay]
            follow = candles[-delay:]
            sign = 1 if direction is TrendDirection.UP else -1
            origin = anchor[-5].open
            displacement = sign * (anchor[-1].close - origin)
            if displacement <= 0 or any(
                sign * (c.close - origin) < displacement * Decimal("0.70") for c in follow
            ):
                continue
            windows = tuple(
                _window_features(anchor[-size:], baseline,
                                 raw_sigma=features.raw_sigma_1m, tick_size=tick_size)
                for size in (5, 10, 15)
            )
            primary = windows[0]
            if (
                primary.single_candle_contribution <= policy.max_single_candle_contribution
                or any(w.direction is not direction for w in windows)
            ):
                continue
            if not any(
                sign * (c.close - previous.close) > 0
                for previous, c in zip((anchor[-1], *follow[:-1]), follow, strict=True)
            ):
                continue
            retained = replace(primary, single_candle_contribution=Decimal(0))
            result = self._score_windows(
                replace(features, windows=(retained, *windows[1:])), execution
            )
            if result.score >= self.artifact.lifecycle.score_threshold:
                return result
        return direct

    def _score_windows(
        self,
        features: TrendFeatureEvaluation,
        execution: TrendExecutionEvidence | None,
    ) -> TrendScoreResult:
        policy = self.artifact.detector
        primary = features.window(5)
        medium = features.window(10)
        long = features.window(15)
        opposite = (
            TrendDirection.DOWN
            if primary.direction is TrendDirection.UP
            else TrendDirection.UP
        )
        confirmation = medium
        absolute_returns = {
            5: abs(math.expm1(primary.net_log_return)),
            10: abs(math.expm1(medium.net_log_return)),
            15: abs(math.expm1(long.net_log_return)),
        }
        if (
            primary.direction is TrendDirection.NEUTRAL
            or confirmation.direction is opposite
            or long.direction is not primary.direction
            or absolute_returns[5] < policy.min_abs_return_5m
            or absolute_returns[10] < policy.min_abs_return_10m
            or absolute_returns[15] < policy.min_abs_return_15m
            or primary.return_vol_strength < policy.return_vol_strength
            or float(primary.directional_efficiency) < policy.directional_efficiency
            or float(primary.progressive_close_ratio) < policy.progressive_close_ratio
            or primary.r_squared < policy.regression_fit
            or float(primary.structure) < policy.structure
            or float(primary.pullback_ratio) > policy.max_pullback_ratio
            or float(primary.single_candle_contribution)
            > policy.max_single_candle_contribution
        ):
            return TrendScoreResult(primary.direction, 0.0, None, ())
        execution_component = 100.0
        if execution is not None:
            deviation = (
                abs(execution.last_price - execution.mark_price)
                / execution.mark_price
                * 10_000
                if execution.mark_price > 0
                else math.inf
            )
            if (
                execution.spread_bps > policy.max_spread_bps
                or deviation > policy.max_last_mark_bps
                or execution.age_ms > policy.max_execution_age_ms
                or execution.top_book_notional < policy.min_top_book_notional
            ):
                return TrendScoreResult(primary.direction, 0.0, None, ())
            # Execution is a pass/fail gate. Keeping the component fixed after a
            # pass makes WebSocket/REST (or REST/REST) rescoring deterministic.
            execution_component = 100.0
        agreement = 100.0 if confirmation.direction is primary.direction else 50.0
        components = TrendComponents(
            slope=min(100.0, 100 * primary.return_vol_strength / policy.return_vol_strength),
            efficiency=100 * float(primary.directional_efficiency),
            progressive=100 * float(primary.progressive_close_ratio),
            structure=100 * float(primary.structure),
            return_vol=100 * primary.r_squared,
            participation=agreement,
            execution=execution_component,
        )
        score = (
            components.slope * 0.25
            + components.efficiency * 0.20
            + components.progressive * 0.15
            + components.structure * 0.15
            + components.return_vol * 0.10
            + components.participation * 0.10
            + components.execution * 0.05
        )
        return TrendScoreResult(primary.direction, min(100.0, score), components, ())
