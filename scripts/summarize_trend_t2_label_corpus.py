"""Aggregate T2 consensus files and emit remaining per-label deficits."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from top_futures_notification_bot.trend_label_corpus import summarize_corpus


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("consensus", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = summarize_corpus(args.consensus, args.output)
    except (OSError, ValueError) as exc:
        print(f"corpus summary failed: {exc}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
