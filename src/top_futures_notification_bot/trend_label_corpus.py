"""Aggregate adjudicated labeling sessions and compute the T2 minimum-sample gate."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from top_futures_notification_bot.trend_label_review import LABELS, MINIMUM_CLASS_COUNTS


def summarize_corpus(consensus_paths: Sequence[Path], output: Path) -> Path:
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    sessions: list[dict[str, Any]] = []
    for path in consensus_paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(f"{path} must contain an array")
        session_counts: Counter[str] = Counter()
        for row in payload:
            if not isinstance(row, dict):
                raise ValueError("consensus rows must be objects")
            sample_id = row.get("sample_id")
            label = row.get("label")
            if not isinstance(sample_id, str) or not sample_id or sample_id in seen:
                raise ValueError("consensus sample IDs must be non-empty and globally unique")
            if label not in LABELS:
                raise ValueError(f"unsupported consensus label: {label}")
            seen.add(sample_id)
            counts[label] += 1
            session_counts[label] += 1
        sessions.append(
            {
                "path": str(path.resolve()),
                "sample_count": len(payload),
                "counts": dict(session_counts),
            }
        )
    complete_counts = {label: counts[label] for label in LABELS}
    shortages = {
        label: max(0, required - complete_counts[label])
        for label, required in MINIMUM_CLASS_COUNTS.items()
    }
    ready = not any(shortages.values())
    payload = {
        "schema_version": "trend-t2-label-corpus-progress-v1",
        "session_count": len(sessions),
        "sample_count": len(seen),
        "sessions": sessions,
        "counts": complete_counts,
        "minimum_required": dict(MINIMUM_CLASS_COUNTS),
        "shortages": shortages,
        "minimum_sample_gate": "PASS" if ready else "BLOCKED",
        "threshold_selection": "READY" if ready else "BLOCKED",
        "holdout_audit": "NOT_RUN",
        "production_decision": "NO_GO",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output
