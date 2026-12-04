from __future__ import annotations

import json
from copy import deepcopy
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.t0_dataset import (
    Candle,
    audit_labels,
    audit_reviews,
    audit_split_leakage,
    balanced_select,
    canonical_sha256,
    classify_stratum,
    cohen_kappa,
    generate_combined_evidence,
    generate_evidence,
    merge_review_outputs,
    mine_candidates,
    normalize_reviewer_records,
    parse_candle,
    progressive_reveal,
    reviewer_packet,
    split_for,
    supplemental_select,
)


def candle(minute: int, close: float) -> Candle:
    value = str(close)
    return Candle(minute * 60_000, value, value, value, value, "1000", 100)


def raw(minute: int, close: str = "100") -> list[object]:
    opened = minute * 60_000
    return [opened, close, close, close, close, "1", opened + 59_999, "100", 10, "0", "0", "0"]


def test_parse_contract_and_gap() -> None:
    assert parse_candle(raw(1)).close == "100"
    malformed = raw(1)
    malformed[2] = "99"
    with pytest.raises(ValueError, match="OHLC"):
        parse_candle(malformed)
    with pytest.raises(ValueError, match="gap"):
        mine_candidates("BTCUSDT", [candle(0, 100), candle(2, 101)])


def test_strata_are_deterministic_and_symmetric() -> None:
    up = [candle(index, 100 + index) for index in range(15)]
    down = [candle(index, 100 - index) for index in range(15)]
    assert classify_stratum(up) == "UP_CANDIDATE"
    assert classify_stratum(down) == "DOWN_CANDIDATE"
    assert classify_stratum(up) == classify_stratum(deepcopy(up))


def test_spike_chop_and_neutral_strata() -> None:
    spike_values = [100, 100, 100, 100, 118, 108, 102, 101, 100, 100, 100, 100, 100, 100, 100]
    chop_values = [100, 103, 99, 104, 100, 105, 101, 106, 102, 107, 103, 108, 104, 109, 105]
    flat_values = [100] * 15
    assert (
        classify_stratum([candle(i, value) for i, value in enumerate(spike_values)])
        == "SPIKE_CANDIDATE"
    )
    assert (
        classify_stratum([candle(i, value) for i, value in enumerate(chop_values)])
        == "CHOP_CANDIDATE"
    )
    assert (
        classify_stratum([candle(i, value) for i, value in enumerate(flat_values)])
        == "NO_TREND_CANDIDATE"
    )


def test_balanced_selection_purges_near_overlap() -> None:
    series = [candle(index, 100 + index) for index in range(300)]
    candidates = mine_candidates("BTCUSDT", series, stride_minutes=15)
    selected = balanced_select(candidates, {"UP_CANDIDATE": 10})
    assert len(selected) >= 2
    assert all(
        right.start_time_ms - left.start_time_ms >= 90 * 60_000
        for left, right in pairwise(selected)
    )


def test_split_is_group_deterministic() -> None:
    day = 1_800_000_000_000
    assert split_for("BTCUSDT", day) == split_for("BTCUSDT", day + 60 * 60_000)
    assert split_for("BTCUSDT", day) == split_for("BTCUSDT", day + 10 * 86_400_000)
    assert split_for("BTCUSDT", day) in {"CALIBRATION", "VALIDATION", "HOLDOUT"}


def test_label_audit_minimums_and_concentration() -> None:
    records: list[dict[str, object]] = []
    requirements = {
        "UP": 40,
        "DOWN": 40,
        "SPIKE_REVERSAL": 40,
        "CHOP": 40,
        "NO_TREND": 80,
        "INSUFFICIENT": 20,
    }
    index = 0
    for label, count in requirements.items():
        for _ in range(count):
            records.append(
                {
                    "sample_id": str(index),
                    "label": label,
                    "symbol": f"S{index % 20}USDT",
                    "onset_time_ms": 1,
                    "confirmable_time_ms": 2,
                    "end_time_ms": 3,
                    "reviewer": "A",
                    "confidence": "HIGH",
                    "reason": "fixture",
                    "source_sha256": "a" * 64,
                    "dataset_split": "CALIBRATION",
                }
            )
            index += 1
    report = audit_labels(records)
    assert report["passes_minimums"] is True
    broken = deepcopy(records)
    broken[0]["confirmable_time_ms"] = 4
    assert audit_labels(broken)["passes_minimums"] is False


def test_kappa_and_review_alignment() -> None:
    labels = ["UP", "DOWN", "NO_TREND", "SPIKE_REVERSAL", "CHOP", "INSUFFICIENT"] * 4
    assert cohen_kappa(labels, labels) == 1.0
    review = [{"sample_id": str(index), "label": label} for index, label in enumerate(labels)]
    report = audit_reviews(review, deepcopy(review))
    assert report["passes_kappa"] is True
    assert report["disagreements"] == []
    with pytest.raises(ValueError, match="sets differ"):
        audit_reviews(review, review[:-1])


def test_canonical_hash_progressive_reveal_and_preroll() -> None:
    assert canonical_sha256({"b": 2, "a": 1}) == canonical_sha256({"a": 1, "b": 2})
    series = [candle(index, 100 + index) for index in range(120)]
    candidate = mine_candidates("BTCUSDT", series)[0]
    packet = reviewer_packet(candidate)
    assert packet["pre_roll_candles"] == 75
    cutoff = candidate.start_time_ms + 5 * 60_000 - 1
    revealed = progressive_reveal(packet, cutoff)
    assert all(item["open_time_ms"] + 59_999 <= cutoff for item in revealed["candles"])
    assert len(revealed["candles"]) < len(packet["candles"])


def test_split_leakage_audit() -> None:
    records = [
        {
            "symbol": "BTCUSDT",
            "start_time_ms": 0,
            "end_time_ms": 60_000,
            "dataset_split": "CALIBRATION",
        },
        {
            "symbol": "BTCUSDT",
            "start_time_ms": 120_000,
            "end_time_ms": 180_000,
            "dataset_split": "HOLDOUT",
        },
    ]
    report = audit_split_leakage(records)
    assert report["passes"] is False
    assert report["mixed_groups"]


def test_supplemental_selection_excludes_existing_and_purges() -> None:
    up = mine_candidates("UPUSDT", [candle(index, 100 + index) for index in range(500)])
    down = mine_candidates("DOWNUSDT", [candle(index, 600 - index) for index in range(500)])
    existing_candidate = up[0]
    existing = [reviewer_packet(existing_candidate)]
    selected = supplemental_select(
        [*up, *down],
        existing,
        quotas={"UP_CANDIDATE": 1, "DOWN_CANDIDATE": 1},
    )
    assert {item.stratum for item in selected} == {"UP_CANDIDATE", "DOWN_CANDIDATE"}
    assert all(item.sample_id != existing_candidate.sample_id for item in selected)
    selected_up = next(item for item in selected if item.stratum == "UP_CANDIDATE")
    assert selected_up.start_time_ms - existing_candidate.end_time_ms >= 90 * 60_000


def test_normalize_and_evidence_report_exact_schema(tmp_path: Path) -> None:
    packets: list[dict[str, object]] = []
    for index, label in enumerate(
        ["UP", "DOWN", "NO_TREND", "SPIKE_REVERSAL", "CHOP", "INSUFFICIENT"]
    ):
        candles: list[object] = []
        packets.append(
            {
                "sample_id": str(index),
                "symbol": f"S{index}USDT",
                "start_time_ms": index * 10_000_000,
                "end_time_ms": index * 10_000_000 + 60_000,
                "source_sha256": canonical_sha256(candles),
                "dataset_split": split_for(f"S{index}USDT", 0),
                "candles": candles,
                "review": {
                    "label": label,
                    "onset_time_ms": 1,
                    "confirmable_time_ms": 2,
                    "end_time_ms": 3,
                    "confidence": "HIGH",
                    "reason": "fixture",
                },
            }
        )
    normalized = normalize_reviewer_records(packets, "A")
    assert normalized[0]["reviewer"] == "A"
    assert set(normalized[0]) == {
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
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "review").mkdir()
    (tmp_path / "review" / "reviewer-a.json").write_text(json.dumps(packets), encoding="utf-8")
    reviewer_a = tmp_path / "a.json"
    reviewer_b = tmp_path / "b.json"
    reviewer_a.write_text(json.dumps(packets), encoding="utf-8")
    reviewer_b.write_text(json.dumps(packets), encoding="utf-8")
    evidence = generate_evidence(tmp_path, reviewer_a, reviewer_b)
    assert evidence["reviewer_a"]["temporal_errors"] == 0
    assert evidence["agreement"]["kappa"] == 1.0
    assert evidence["split_audit"]["passes"] is True
    assert evidence["packet_integrity"]["reviewer_a"]["passes"] is True
    flat_outputs: list[dict[str, Any]] = []
    for item in packets:
        flat = {"sample_id": item["sample_id"]}
        flat.update(cast(dict[str, Any], item["review"]))
        flat_outputs.append(flat)
    nested_outputs = [
        {"sample_id": item["sample_id"], "review": item["review"]} for item in packets
    ]
    assert merge_review_outputs(packets, flat_outputs) == merge_review_outputs(
        packets, nested_outputs
    )


def test_combined_evidence_checks_continuous_and_owner_refs(tmp_path: Path) -> None:
    review_dir = tmp_path / "review"
    continuous_dir = tmp_path / "continuous"
    review_dir.mkdir()
    continuous_dir.mkdir()
    candles: list[object] = []
    packet = {
        "sample_id": "one",
        "symbol": "BTCUSDT",
        "start_time_ms": 1,
        "end_time_ms": 3,
        "source_sha256": canonical_sha256(candles),
        "dataset_split": split_for("BTCUSDT", 0),
        "candles": candles,
    }
    label = {
        "sample_id": "one",
        "label": "UP",
        "onset_time_ms": 1,
        "confirmable_time_ms": 2,
        "end_time_ms": 3,
        "confidence": "HIGH",
        "reason": "fixture",
    }
    packet_path, label_a, label_b = (
        review_dir / "packet.json",
        review_dir / "a.json",
        review_dir / "b.json",
    )
    packet_path.write_text(json.dumps([packet]), encoding="utf-8")
    label_a.write_text(json.dumps([label]), encoding="utf-8")
    label_b.write_text(json.dumps([label]), encoding="utf-8")
    captures = []
    continuous_payload = list(range(24 * 60))
    for index in range(20):
        symbol = f"S{index}USDT"
        (continuous_dir / f"{symbol}.json").write_text(
            json.dumps(continuous_payload), encoding="utf-8"
        )
        captures.append(
            {
                "symbol": symbol,
                "count": len(continuous_payload),
                "sha256": canonical_sha256(continuous_payload),
            }
        )
    (tmp_path / "manifest.json").write_text(
        json.dumps({"continuous_corpus": {"captures": captures}}), encoding="utf-8"
    )
    owner_samples = []
    for index in range(4):
        start = 10_000_000 + index * 10_000_000
        end = start + 60_000
        owner_samples.append(
            {
                "sample_id": str(index),
                "start_time_ms": start,
                "end_time_ms": end,
                "fetch_start_time_ms": start - 75 * 60_000,
                "verified_candle_count_with_75m_preroll": 77,
                "preroll_payload_sha256": "a" * 64,
            }
        )
    owner_path = tmp_path / "owner.json"
    owner_path.write_text(json.dumps({"samples": owner_samples}), encoding="utf-8")
    evidence = generate_combined_evidence(tmp_path, [packet_path], [label_a], [label_b], owner_path)
    assert evidence["sample_id_overlaps"] == []
    assert evidence["continuous_corpus"]["passes"] is True
    assert evidence["owner_references"]["passes"] is True
    assert evidence["passes"] is False  # Minimum label counts intentionally absent.
