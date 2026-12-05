"""Evaluate dual-review agreement and gate T2 threshold/holdout execution."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from top_futures_notification_bot.trend_label_review import (
    evaluate_consensus,
    evaluate_review,
    load_array,
    load_object,
    write_review_decision,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labeling_directory", type=Path)
    return parser.parse_args()


def main() -> int:
    root = parse_args().labeling_directory
    try:
        agreement = evaluate_review(
            load_object(root / "blind-packet.json"),
            load_array(root / "reviewer-a-labels.json"),
            load_array(root / "reviewer-b-labels.json"),
        )
        gate = evaluate_consensus(
            load_object(root / "blind-packet.json"),
            load_array(root / "consensus-labels.json"),
        )
        output = write_review_decision(
            agreement=agreement, gate=gate, output=root / "label-review-report.json"
        )
    except (OSError, ValueError) as exc:
        print(f"label review failed: {exc}", file=sys.stderr)
        return 2
    print(output)
    print(
        f"agreement={agreement.raw_agreement:.4f} kappa={agreement.cohen_kappa:.4f} "
        f"minimum_gate={gate.passed}"
    )
    return 0 if agreement.cohen_kappa >= 0.70 and gate.passed else 3


if __name__ == "__main__":
    raise SystemExit(main())
