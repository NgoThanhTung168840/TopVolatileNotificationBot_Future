from __future__ import annotations

import json
from pathlib import Path

from top_futures_notification_bot.trend_insufficient_fixtures import (
    MUTATIONS,
    build_insufficient_packet,
)


def _candle(index: int) -> dict[str, object]:
    return {
        "symbol": "TESTUSDT",
        "open_time_ms": index * 60_000,
        "close_time_ms": index * 60_000 + 59_999,
        "open": "1.0",
        "high": "1.1",
        "low": "0.9",
        "close": "1.0",
    }


def test_builds_twenty_blind_balanced_contract_fixtures(tmp_path: Path) -> None:
    source = {
        "samples": [
            {
                "sample_id": f"source-{index}",
                "symbol": "TESTUSDT",
                "dataset_split": "CALIBRATION",
                "pre_roll_count": 60,
                "review_count": 30,
                "interval_start_ms": 60 * 60_000,
                "interval_end_ms": 90 * 60_000 - 1,
                "source_sha256": "old",
                "candles": [_candle(candle) for candle in range(90)],
            }
            for index in range(20)
        ]
    }
    source_path = tmp_path / "source.json"
    source_path.write_text(json.dumps(source), encoding="utf-8")
    packet_path, manifest_path = build_insufficient_packet(
        source_packet_path=source_path, output_directory=tmp_path / "fixtures"
    )
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert packet["sample_count"] == 20
    assert all("label" not in sample for sample in packet["samples"])
    assert manifest["mutation_counts"] == {mutation: 4 for mutation in MUTATIONS}
    assert len(packet["samples"][0]["candles"]) == 74
    assert len(packet["samples"][1]["candles"]) == 89
    assert packet["samples"][2]["candles"][40] == packet["samples"][2]["candles"][41]
