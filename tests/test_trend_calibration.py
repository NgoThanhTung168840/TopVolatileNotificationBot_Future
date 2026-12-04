from decimal import Decimal

import pytest

from top_futures_notification_bot.trend_calibration import (
    COMPONENT_WEIGHTS,
    BucketEvidence,
    CalibrationPoint,
    DatasetSplit,
    ExecutionSnapshot,
    MarketBucket,
    ReplayObservation,
    ScoredCase,
    TrendLabel,
    TrendVeto,
    VetoPolicy,
    audit_holdout_once,
    bootstrap_precision_interval,
    causal_replay,
    fit_bucket_boundaries,
    fit_calibration,
    score_trend,
    select_threshold,
)
from top_futures_notification_bot.trend_features import (
    TrendDirection,
    TrendFeatureEvaluation,
    TrendWindowFeatures,
)

BUCKET = MarketBucket("liquid", "normal")


def calibration():
    return fit_calibration(
        [
            CalibrationPoint(DatasetSplit.CALIBRATION, BUCKET, feature, value)
            for feature in ("slope_strength", "return_vol_strength", "participation")
            for value in (1.0, 2.0, 3.0, 4.0)
        ],
        version="t2-test-v1",
    )


def window(minutes: int, direction: TrendDirection = TrendDirection.UP):
    return TrendWindowFeatures(
        minutes=minutes,
        direction=direction,
        net_log_return=0.05,
        beta=0.01,
        r_squared=0.9,
        projected_move=0.05,
        sigma_1m=0.01,
        tick_floor=0.0001,
        slope_strength=2.0,
        return_vol_strength=3.0,
        directional_efficiency=Decimal("0.8"),
        progressive_close_ratio=Decimal("0.75"),
        structure=Decimal("0.7"),
        pullback_ratio=Decimal("0.1"),
        single_candle_contribution=Decimal("0.4"),
        max_upper_wick_ratio=Decimal("0.1"),
        max_lower_wick_ratio=Decimal("0.1"),
        rvol=Decimal("2"),
        activity_ratio=Decimal("2"),
    )


def features(w10_direction: TrendDirection = TrendDirection.UP):
    return TrendFeatureEvaluation(
        "TESTUSDT",
        10_000,
        9_000,
        0.01,
        (window(5), window(10, w10_direction), window(15)),
    )


POLICY = VetoPolicy(0.6, 0.5, 0.5, 10, 20, 2_000)
EXECUTION = ExecutionSnapshot(2, 4, 200)


def test_calibration_is_calibration_only_and_deterministic():
    fitted = calibration()
    assert fitted.map(BUCKET, "slope_strength", 2.0) == 50
    assert fitted.dataset_fingerprint == calibration().dataset_fingerprint
    with pytest.raises(ValueError, match="cannot fit"):
        fit_calibration([CalibrationPoint(DatasetSplit.HOLDOUT, BUCKET, "slope", 1)], version="bad")
    with pytest.raises(TypeError):
        fitted.cdfs[(BUCKET.key, "new")] = fitted.cdfs[(BUCKET.key, "slope_strength")]


def test_approved_weights_are_exact_and_immutable():
    assert tuple(COMPONENT_WEIGHTS.values()) == (25, 20, 15, 15, 10, 10, 5)
    with pytest.raises(TypeError):
        COMPONENT_WEIGHTS["slope"] = 99


def test_weighted_score_and_regression_modifier():
    result = score_trend(
        features(), bucket=BUCKET, calibration=calibration(), policy=POLICY, execution=EXECUTION
    )
    assert not result.vetoes
    assert result.components is not None
    assert result.components.slope == pytest.approx(45)
    expected = 45 * 0.25 + 80 * 0.20 + 75 * 0.15 + 70 * 0.15 + 75 * 0.10 + 50 * 0.10 + 80 * 0.05
    assert result.score == pytest.approx(expected)


def test_neutral_or_opposite_secondary_horizons_never_boost_magnitude():
    same = score_trend(
        features(), bucket=BUCKET, calibration=calibration(), policy=POLICY, execution=EXECUTION
    )
    neutral = score_trend(
        features(TrendDirection.NEUTRAL),
        bucket=BUCKET,
        calibration=calibration(),
        policy=POLICY,
        execution=EXECUTION,
    )
    assert same.components is not None and neutral.components is not None
    assert neutral.components.slope < same.components.slope
    opposite_w15 = TrendFeatureEvaluation(
        "TESTUSDT", 10_000, 9_000, 0.01, (window(5), window(10), window(15, TrendDirection.DOWN))
    )
    modified = score_trend(
        opposite_w15,
        bucket=BUCKET,
        calibration=calibration(),
        policy=POLICY,
        execution=EXECUTION,
    )
    assert modified.components is not None
    assert modified.components.slope < same.components.slope


@pytest.mark.parametrize(
    ("evaluation", "execution", "veto"),
    [
        (features(TrendDirection.DOWN), EXECUTION, TrendVeto.W10_CONFLICT),
        (features(), None, TrendVeto.EXECUTION_UNAVAILABLE),
        (features(), ExecutionSnapshot(100, 4, 200), TrendVeto.EXECUTION_ANOMALY),
    ],
)
def test_vetoes_fail_closed(evaluation, execution, veto):
    result = score_trend(
        evaluation, bucket=BUCKET, calibration=calibration(), policy=POLICY, execution=execution
    )
    assert result.score == 0
    assert veto in result.vetoes


def test_invalid_policy_and_missing_participation_fail_closed():
    invalid = VetoPolicy(0.6, 0.5, 0.5, 0, 20, 2_000)
    with pytest.raises(ValueError, match="finite, valid"):
        score_trend(
            features(),
            bucket=BUCKET,
            calibration=calibration(),
            policy=invalid,
            execution=EXECUTION,
        )
    evaluation = features()
    missing = tuple(
        item
        if item.minutes != 5
        else TrendWindowFeatures(
            **{
                field: getattr(item, field)
                for field in item.__dataclass_fields__
                if field not in {"rvol", "activity_ratio"}
            },
            rvol=None,
            activity_ratio=None,
        )
        for item in evaluation.windows
    )
    result = score_trend(
        TrendFeatureEvaluation("TESTUSDT", 10_000, 9_000, 0.01, missing),
        bucket=BUCKET,
        calibration=calibration(),
        policy=POLICY,
        execution=EXECUTION,
    )
    assert result.vetoes == (TrendVeto.PARTICIPATION_UNAVAILABLE,)


def cases(split=DatasetSplit.VALIDATION):
    return [
        ScoredCase("up", split, TrendLabel.UP, 80, TrendDirection.UP, 0, 120_000),
        ScoredCase("down", split, TrendLabel.DOWN, 78, TrendDirection.DOWN, 0, 180_000),
        ScoredCase("none", split, TrendLabel.NONE, 60, TrendDirection.UP),
        ScoredCase("spike", split, TrendLabel.NONE, 55, TrendDirection.UP, spike=True),
    ]


def test_threshold_selection_is_validation_only_and_reports_sensitivity():
    decision = select_threshold(cases(), [55, 60, 75, 90])
    assert decision.production_ready
    assert decision.threshold == 75
    assert set(decision.sensitivity) == {-5, 0, 5}
    assert decision.metrics is not None and decision.metrics.tp == 2
    with pytest.raises(ValueError, match="validation-only"):
        select_threshold(cases(DatasetSplit.HOLDOUT), [75])


def test_no_go_does_not_invent_threshold():
    decision = select_threshold(cases(), [90])
    assert not decision.production_ready
    assert decision.threshold is None
    assert decision.sensitivity == {}


def test_wrong_direction_is_fp_and_fn_and_direction_precision_uses_predictions():
    wrong = [
        ScoredCase("wrong", DatasetSplit.VALIDATION, TrendLabel.DOWN, 80, TrendDirection.UP),
        ScoredCase("right", DatasetSplit.VALIDATION, TrendLabel.UP, 80, TrendDirection.UP),
    ]
    metric = select_threshold(wrong, [75], precision_floor=0).metrics
    assert metric is None  # per-direction floor still rejects this candidate
    from top_futures_notification_bot.trend_calibration import evaluate_threshold

    raw = evaluate_threshold(wrong, 75)
    assert (raw.tp, raw.fp, raw.fn) == (1, 1, 1)
    assert raw.precision == 0.5
    assert raw.up_precision == 0.5


def test_holdout_is_audit_only_and_replay_is_causal():
    metric = audit_holdout_once(cases(DatasetSplit.HOLDOUT), threshold=75)
    assert metric.precision == 1
    bad = [ScoredCase("future", DatasetSplit.HOLDOUT, TrendLabel.UP, 80, TrendDirection.UP, 10, 0)]
    with pytest.raises(ValueError, match="before confirmable"):
        audit_holdout_once(bad, threshold=75)


def test_bootstrap_precision_ci_is_reproducible():
    first = bootstrap_precision_interval(cases(), threshold=75, iterations=200, seed=7)
    assert first == bootstrap_precision_interval(cases(), threshold=75, iterations=200, seed=7)
    assert 0 <= first[0] <= first[1] <= 1


def test_bucket_boundaries_are_calibration_only_and_frozen():
    evidence = [
        BucketEvidence(DatasetSplit.CALIBRATION, float(index), float(index * 2))
        for index in range(1, 10)
    ]
    boundaries = fit_bucket_boundaries(evidence, version="b1")
    assert (
        boundaries.evidence_fingerprint
        == fit_bucket_boundaries(list(reversed(evidence)), version="b1").evidence_fingerprint
    )
    assert boundaries.assign(liquidity=1, volatility=2).key == "L0/V0"
    with pytest.raises(ValueError, match="calibration-only"):
        fit_bucket_boundaries([BucketEvidence(DatasetSplit.HOLDOUT, 1, 1)], version="bad")


def test_causal_replay_uses_first_threshold_crossing_and_rejects_lookahead():
    observations = [
        ReplayObservation(
            "a", DatasetSplit.VALIDATION, TrendLabel.UP, 60_000, 59_999, 0, 70, TrendDirection.UP
        ),
        ReplayObservation(
            "a", DatasetSplit.VALIDATION, TrendLabel.UP, 120_000, 119_999, 0, 80, TrendDirection.UP
        ),
    ]
    result = causal_replay(observations, threshold=75)
    assert result[0].alert_ms == 120_000
    with pytest.raises(ValueError, match="look-ahead"):
        causal_replay(
            [
                ReplayObservation(
                    "x",
                    DatasetSplit.VALIDATION,
                    TrendLabel.NONE,
                    1,
                    2,
                    None,
                    0,
                    TrendDirection.NEUTRAL,
                )
            ],
            threshold=75,
        )


def test_neutral_crossing_is_not_an_alert_or_failed_spike_rejection():
    neutral = ScoredCase(
        "neutral", DatasetSplit.VALIDATION, TrendLabel.NONE, 99, TrendDirection.NEUTRAL, spike=True
    )
    from top_futures_notification_bot.trend_calibration import evaluate_threshold

    metric = evaluate_threshold([neutral], 75)
    assert (metric.fp, metric.tn, metric.spike_rejection) == (0, 1, 1)
    replayed = causal_replay(
        [
            ReplayObservation(
                "n",
                DatasetSplit.VALIDATION,
                TrendLabel.NONE,
                1,
                1,
                None,
                99,
                TrendDirection.NEUTRAL,
            )
        ],
        threshold=75,
    )
    assert replayed[0].alert_ms is None


def test_replay_rejects_changing_spike_provenance():
    with pytest.raises(ValueError, match="provenance"):
        causal_replay(
            [
                ReplayObservation(
                    "p",
                    DatasetSplit.VALIDATION,
                    TrendLabel.NONE,
                    1,
                    1,
                    None,
                    1,
                    TrendDirection.UP,
                    False,
                ),
                ReplayObservation(
                    "p",
                    DatasetSplit.VALIDATION,
                    TrendLabel.NONE,
                    2,
                    2,
                    None,
                    2,
                    TrendDirection.UP,
                    True,
                ),
            ],
            threshold=75,
        )
