from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from top_futures_notification_bot.trend_calibration import DatasetSplit
from top_futures_notification_bot.trend_dataset_calibration import (
    DatasetValidation,
    PreparationResult,
    observed_decimal_quantum,
    temporal_splits,
    validate_capture,
    write_preparation_artifacts,
)


def test_temporal_split_is_strict_60_20_20_and_causal() -> None:
    cutoffs = [1_000_000 + index * 60_000 for index in range(360)]
    splits = temporal_splits(cutoffs)
    assert list(splits.values()).count(DatasetSplit.CALIBRATION) == 216
    assert list(splits.values()).count(DatasetSplit.VALIDATION) == 72
    assert list(splits.values()).count(DatasetSplit.HOLDOUT) == 72
    assert splits[cutoffs[215]] is DatasetSplit.CALIBRATION
    assert splits[cutoffs[216]] is DatasetSplit.VALIDATION
    assert splits[cutoffs[288]] is DatasetSplit.HOLDOUT
    with pytest.raises(ValueError):
        temporal_splits(cutoffs[:-1])


def test_historical_split_applies_ninety_minute_purges() -> None:
    cutoffs = [1_000_000 + index * 60_000 for index in range(1_000)]
    splits = temporal_splits(cutoffs, purge_cycles=90)
    assert len(splits) == 820
    ordered = sorted(splits)
    calibration_end = max(key for key, value in splits.items() if value is DatasetSplit.CALIBRATION)
    validation_start = min(key for key, value in splits.items() if value is DatasetSplit.VALIDATION)
    validation_end = max(key for key, value in splits.items() if value is DatasetSplit.VALIDATION)
    holdout_start = min(key for key, value in splits.items() if value is DatasetSplit.HOLDOUT)
    assert validation_start - calibration_end == 91 * 60_000
    assert holdout_start - validation_end == 91 * 60_000
    assert ordered == sorted(ordered)


def test_observed_decimal_quantum_is_deterministic_and_strict() -> None:
    assert str(observed_decimal_quantum(["1.20", "1.234", "5"])) == "0.001"
    with pytest.raises(ValueError):
        observed_decimal_quantum([])
    with pytest.raises(ValueError):
        observed_decimal_quantum(["NaN"])


def test_validation_fails_closed_on_incomplete_and_bad_hash(tmp_path: Path) -> None:
    for name in ("candles.jsonl", "execution.jsonl", "errors.jsonl"):
        (tmp_path / name).write_text("", encoding="utf-8")
    manifest = {
        "status": "INTERRUPTED",
        "symbols": [f"S{index}USDT" for index in range(20)],
        "counts": {"cycles": 0, "execution": 0, "rejections": 0},
        "files": {
            name: {"sha256": "0" * 64}
            for name in ("candles.jsonl", "execution.jsonl", "errors.jsonl")
        },
    }
    result = validate_capture(tmp_path, manifest, [], [])
    assert not result.valid
    assert "MANIFEST_NOT_COMPLETE" in result.reasons
    assert any(reason.startswith("HASH_MISMATCH") for reason in result.reasons)


def test_artifact_writer_preserves_no_go_and_null_threshold(tmp_path: Path) -> None:
    validation = DatasetValidation(True, (), 360, 20, 7200, 8680, 0, 1, 2)
    result = PreparationResult(
        validation,
        (),
        None,
        None,
        "NO_GO",
        "MISSING_REVIEWED_LABELS_FOR_THRESHOLD_AND_HOLDOUT",
    )
    draft_path = write_preparation_artifacts(result, tmp_path / "prepared")
    payload = json.loads(draft_path.read_text(encoding="utf-8"))
    assert payload["production_decision"] == "NO_GO"
    assert payload["threshold"] is None
    assert payload["veto_policy"] is None
    feature_hash = hashlib.sha256(
        (tmp_path / "prepared" / "feature-snapshots.jsonl").read_bytes()
    ).hexdigest()
    assert feature_hash == hashlib.sha256(b"").hexdigest()
