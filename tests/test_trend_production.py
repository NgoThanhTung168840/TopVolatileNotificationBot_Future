from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from top_futures_notification_bot.config import Settings
from top_futures_notification_bot.service import compose_service
from top_futures_notification_bot.telegram import DeliveryResult
from top_futures_notification_bot.trend_features import (
    TrendCandle,
    TrendFeatureEvaluation,
    evaluate_trend_features,
)
from top_futures_notification_bot.trend_production import (
    FrozenTrendEvaluator,
    load_frozen_trend_artifact,
    trend_artifact_sha256,
)

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = ROOT / "config" / "trend-production-policy-v2.json"


def artifact_digest(path: Path = ARTIFACT) -> str:
    return trend_artifact_sha256(json.loads(path.read_text(encoding="utf-8")))


def feature_series(move: Decimal) -> TrendFeatureEvaluation:
    candles: list[TrendCandle] = []
    previous = Decimal("100")
    for index in range(75):
        close = (
            Decimal("100")
            if index < 60
            else Decimal("100") * (Decimal(1) + move * Decimal(index - 59) / Decimal(15))
        )
        opened = index * 60_000
        candles.append(
            TrendCandle(
                symbol="ABCUSDT",
                open_time_ms=opened,
                close_time_ms=opened + 59_999,
                open=previous,
                high=max(previous, close),
                low=min(previous, close),
                close=close,
                quote_volume=Decimal("100000"),
                trade_count=100,
                is_closed=True,
                source_event_time_ms=opened + 59_999,
            )
        )
        previous = close
    return evaluate_trend_features(
        candles,
        evaluation_time_ms=candles[-1].close_time_ms + 1,
        tick_size=Decimal("0.001"),
    )


class StubDelivery:
    async def send(self, parts: tuple[str, ...], *, deadline: object) -> DeliveryResult:
        assert parts and deadline is not None
        return DeliveryResult(True, 1, 1)


def test_checked_in_trend_artifact_is_authenticated_and_complete() -> None:
    digest = artifact_digest()

    policy = load_frozen_trend_artifact(str(ARTIFACT), digest)

    assert policy.sha256 == digest
    assert policy.lifecycle.score_threshold == 65
    assert policy.detector.return_vol_strength == 3
    assert policy.detector.min_abs_return_5m == 0.02
    assert policy.detector.min_abs_return_10m == 0.035
    assert policy.detector.min_abs_return_15m == 0.05


def test_strong_move_policy_rejects_mild_move_and_accepts_large_aligned_move() -> None:
    artifact = load_frozen_trend_artifact(str(ARTIFACT), artifact_digest())
    evaluator = FrozenTrendEvaluator(artifact, tick_sizes={"ABCUSDT": Decimal("0.001")})

    mild = evaluator.score(feature_series(Decimal("0.01")), None)
    strong = evaluator.score(feature_series(Decimal("0.10")), None)

    assert mild.score == 0
    assert strong.score >= artifact.lifecycle.score_threshold


def test_example_environment_pins_checked_in_artifact_hash() -> None:
    digest = artifact_digest()
    example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert f"TREND_CALIBRATION_ARTIFACT_SHA256={digest}" in example


def test_trend_artifact_rejects_hash_mismatch() -> None:
    with pytest.raises(ValueError, match="hash mismatch"):
        load_frozen_trend_artifact(str(ARTIFACT), "0" * 64)


def test_trend_artifact_hash_is_independent_of_windows_line_endings(tmp_path: Path) -> None:
    path = tmp_path / "windows-policy.json"
    content = ARTIFACT.read_text(encoding="utf-8").replace("\n", "\r\n")
    path.write_bytes(content.encode("utf-8"))

    policy = load_frozen_trend_artifact(str(path), artifact_digest())

    assert policy.sha256 == artifact_digest()


def test_trend_artifact_rejects_unapproved_decision(tmp_path: Path) -> None:
    path = tmp_path / "policy.json"
    payload = ARTIFACT.read_text(encoding="utf-8").replace(
        '"production_decision": "GO"', '"production_decision": "NO_GO"'
    )
    path.write_text(payload, encoding="utf-8")
    digest = artifact_digest(path)

    with pytest.raises(ValueError, match="not production-approved"):
        load_frozen_trend_artifact(str(path), digest)


def test_service_composes_authenticated_production_trend_runtime() -> None:
    digest = artifact_digest()
    settings = Settings(
        trend_alert_enabled=True,
        trend_calibration_artifact_path=str(ARTIFACT),
        trend_calibration_artifact_sha256=digest,
    )

    service = compose_service(settings, delivery=StubDelivery())

    assert service.trend_runtime is not None
    assert service.trend_runtime.runtime.shadow is True


def test_service_only_enables_delivery_when_dry_run_is_off_and_telegram_is_enabled() -> None:
    digest = artifact_digest()
    settings = Settings(
        dry_run=False,
        telegram_enabled=True,
        telegram_bot_token="redacted-test-token",
        telegram_chat_id="redacted-test-chat",
        trend_alert_enabled=True,
        trend_calibration_artifact_path=str(ARTIFACT),
        trend_calibration_artifact_sha256=digest,
    )

    service = compose_service(settings, delivery=StubDelivery())

    assert service.trend_runtime is not None
    assert service.trend_runtime.runtime.shadow is False
