"""Create 20 blind controlled fixtures for the T2 INSUFFICIENT label."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from top_futures_notification_bot.trend_insufficient_fixtures import build_insufficient_packet


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_packet", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        packet, manifest = build_insufficient_packet(
            source_packet_path=args.source_packet, output_directory=args.output
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"fixture generation failed: {exc}", file=sys.stderr)
        return 2
    print(packet)
    print(manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
