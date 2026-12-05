from __future__ import annotations

import json
from pathlib import Path

from top_futures_notification_bot.trend_label_corpus import summarize_corpus


def test_corpus_summary_aggregates_and_reports_shortages(tmp_path: Path) -> None:
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(
        json.dumps([{"sample_id": "a", "label": "UP", "reviewer": "ADJUDICATED"}]),
        encoding="utf-8",
    )
    second.write_text(
        json.dumps([{"sample_id": "b", "label": "INSUFFICIENT", "reviewer": "ADJUDICATED"}]),
        encoding="utf-8",
    )
    output = summarize_corpus([first, second], tmp_path / "summary.json")
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["sample_count"] == 2
    assert result["counts"]["UP"] == 1
    assert result["shortages"]["UP"] == 39
    assert result["minimum_sample_gate"] == "BLOCKED"
