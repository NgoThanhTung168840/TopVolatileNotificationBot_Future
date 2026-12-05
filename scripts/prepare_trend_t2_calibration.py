"""Validate a completed T2.1 capture and emit a fail-closed calibration draft."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from top_futures_notification_bot.trend_dataset_calibration import (
    prepare_dataset,
    write_preparation_artifacts,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output = args.output or args.run_directory / "prepared-v1"
    try:
        result = prepare_dataset(args.run_directory)
        draft = write_preparation_artifacts(result, output)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"preparation failed: {exc}", file=sys.stderr)
        return 2
    print(draft)
    print(f"snapshots={len(result.snapshots)} decision={result.production_decision}")
    print(f"blocker={result.blocker}")
    return 0 if result.validation.valid else 2


if __name__ == "__main__":
    raise SystemExit(main())
