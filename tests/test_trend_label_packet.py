from __future__ import annotations

import json
from pathlib import Path

import pytest

from top_futures_notification_bot.trend_label_packet import (
    PRE_ROLL,
    REVIEW_CANDLES,
    _mining_ranks,
    _split_quotas,
    build_label_packet,
)


def feature(direction: str = "UP") -> dict[str, object]:
    return {
        "features": {
            "windows": [
                {
                    "minutes": 5,
                    "direction": direction,
                    "slope_strength": 2.0,
                    "return_vol_strength": 3.0,
                    "efficiency": "0.8",
                    "progressive": "0.75",
                    "r_squared": 0.9,
                    "single_candle_contribution": "0.2",
                    "pullback": "0.1",
                },
                {"minutes": 10, "direction": direction},
            ]
        }
    }


def test_packet_window_contract_is_60_plus_30() -> None:
    assert PRE_ROLL == 60
    assert REVIEW_CANDLES == 30


def test_mining_ranks_are_directional_and_keep_hints_separate() -> None:
    up = _mining_ranks(feature("UP"))
    down = _mining_ranks(feature("DOWN"))
    assert up["UP_CANDIDATE"] > up["DOWN_CANDIDATE"]
    assert down["DOWN_CANDIDATE"] > down["UP_CANDIDATE"]
    assert set(up) == {
        "UP_CANDIDATE",
        "DOWN_CANDIDATE",
        "SPIKE_CHOP_CANDIDATE",
        "NEUTRAL_CANDIDATE",
    }


def test_mining_rejects_missing_windows() -> None:
    with pytest.raises(ValueError):
        _mining_ranks({"features": {"windows": []}})


def test_deficit_quotas_drop_satisfied_neutral_and_sum_to_twenty() -> None:
    quotas = _split_quotas(
        {"UP": 39, "DOWN": 32, "SPIKE_REVERSAL": 27, "CHOP": 24, "NO_TREND": 0}
    )
    for split in ("calibration", "validation", "holdout"):
        assert sum(quotas[split].values()) == 20
        assert quotas[split]["NEUTRAL_CANDIDATE"] == 0
        assert quotas[split]["SPIKE_CHOP_CANDIDATE"] > quotas[split]["DOWN_CANDIDATE"]


def test_deficit_quotas_stop_when_targets_are_met() -> None:
    with pytest.raises(ValueError, match="already met"):
        _split_quotas({"NO_TREND": 0, "INSUFFICIENT": 20})


def test_excluded_window_contract_rejects_invalid_bounds() -> None:
    with pytest.raises(ValueError, match="excluded windows"):
        build_label_packet(
            feature_path=Path("missing"),
            candle_path=Path("missing"),
            output_directory=Path("missing"),
            excluded_windows=(("BTCUSDT", 10, 10),),
        )


def test_blind_packet_fixture_has_no_label_or_stratum(tmp_path: Path) -> None:
    packet = {"blind": True, "labels_present": False, "samples": [{"sample_id": "x"}]}
    path = tmp_path / "packet.json"
    path.write_text(json.dumps(packet), encoding="utf-8")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert "label" not in loaded["samples"][0]
    assert "mining_stratum" not in loaded["samples"][0]
