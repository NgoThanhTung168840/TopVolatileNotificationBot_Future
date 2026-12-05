"""Create blind, controlled contract-error fixtures for the INSUFFICIENT label."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from top_futures_notification_bot.trend_label_packet import _sha256_json

MUTATIONS = ("INSUFFICIENT_WARMUP", "CANDLE_GAP", "DUPLICATE_CANDLE", "OPEN_CANDLE", "INVALID_OHLC")


def build_insufficient_packet(
    *, source_packet_path: Path, output_directory: Path, samples_per_mutation: int = 4
) -> tuple[Path, Path]:
    source = json.loads(source_packet_path.read_text(encoding="utf-8"))
    if not isinstance(source, dict) or not isinstance(source.get("samples"), list):
        raise ValueError("source packet must contain samples")
    required = len(MUTATIONS) * samples_per_mutation
    source_samples = source["samples"]
    if len(source_samples) < required:
        raise ValueError(f"source packet requires at least {required} samples")

    packet_samples: list[dict[str, Any]] = []
    manifest_samples: list[dict[str, Any]] = []
    for index in range(required):
        original = source_samples[index]
        if not isinstance(original, dict):
            raise ValueError("source samples must be objects")
        mutation = MUTATIONS[index % len(MUTATIONS)]
        sample = copy.deepcopy(original)
        source_id = str(sample["sample_id"])
        source_digest = hashlib.sha256(source_id.encode()).hexdigest()[:8]
        sample["sample_id"] = f"T2I-{index + 1:03d}-{source_digest}"
        _mutate(sample, mutation)
        sample["source_sha256"] = _sha256_json(sample["candles"])
        packet_samples.append(sample)
        manifest_samples.append(
            {
                "sample_id": sample["sample_id"],
                "source_sample_id": source_id,
                "mutation": mutation,
                "expected_label": "INSUFFICIENT",
                "source_sha256": sample["source_sha256"],
            }
        )

    packet: Mapping[str, Any] = {
        "schema_version": "trend-t2-blind-label-packet-v1",
        "blind": True,
        "labels_present": False,
        "sample_count": len(packet_samples),
        "samples": packet_samples,
    }
    manifest = {
        "schema_version": "trend-t2-insufficient-fixture-manifest-v1",
        "blind_packet_sha256": _sha256_json(packet),
        "sample_count": len(manifest_samples),
        "mutation_counts": {
            mutation: sum(item["mutation"] == mutation for item in manifest_samples)
            for mutation in MUTATIONS
        },
        "samples": manifest_samples,
        "notice": "Keep this manifest hidden until both blind reviews are complete.",
    }
    target = output_directory.resolve()
    target.mkdir(parents=True, exist_ok=False)
    packet_path = target / "blind-packet.json"
    manifest_path = target / "fixture-manifest.json"
    packet_path.write_text(_json(packet) + "\n", encoding="utf-8")
    manifest_path.write_text(_json(manifest) + "\n", encoding="utf-8")
    return packet_path, manifest_path


def _mutate(sample: dict[str, Any], mutation: str) -> None:
    candles = sample.get("candles")
    if not isinstance(candles, list) or len(candles) < 90:
        raise ValueError("source sample must contain a complete 90-candle window")
    if mutation == "INSUFFICIENT_WARMUP":
        del candles[:16]
        sample["pre_roll_count"] = 44
    elif mutation == "CANDLE_GAP":
        del candles[40]
    elif mutation == "DUPLICATE_CANDLE":
        candles[41] = copy.deepcopy(candles[40])
    elif mutation == "OPEN_CANDLE":
        last = candles[-1]
        last["close_time_ms"] = int(sample["interval_end_ms"]) + 60_000
    elif mutation == "INVALID_OHLC":
        candle = candles[50]
        candle["low"] = str(float(candle["high"]) * 1.01)
    else:
        raise ValueError(f"unsupported fixture mutation: {mutation}")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
