"""Create the blind T2.3 labeling packet from prepared snapshots."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from top_futures_notification_bot.trend_label_packet import build_label_packet


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--deficits",
        type=Path,
        help="JSON object of remaining per-label minimum counts; omits satisfied strata",
    )
    parser.add_argument(
        "--exclude-packet",
        action="append",
        type=Path,
        default=[],
        help="Prior blind packet whose symbol/time windows must not overlap the new packet",
    )
    args = parser.parse_args()
    output = args.output or args.run_directory / "labeling-v1"
    try:
        deficits = None
        if args.deficits:
            loaded = json.loads(args.deficits.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("deficits must be a JSON object")
            nested = loaded.get("shortages")
            deficits = nested if isinstance(nested, dict) else loaded
        excluded_windows: list[tuple[str, int, int]] = []
        for packet_path in args.exclude_packet:
            prior = json.loads(packet_path.read_text(encoding="utf-8"))
            samples = prior.get("samples") if isinstance(prior, dict) else None
            if not isinstance(samples, list):
                raise ValueError("excluded packet must contain samples")
            for sample in samples:
                if not isinstance(sample, dict):
                    raise ValueError("excluded packet samples must be objects")
                excluded_windows.append(
                    (
                        str(sample["symbol"]),
                        int(sample["interval_start_ms"]),
                        int(sample["interval_end_ms"]) + 1,
                    )
                )
        packet, manifest = build_label_packet(
            feature_path=args.run_directory / "prepared-v1" / "feature-snapshots.jsonl",
            candle_path=args.run_directory / "candles.jsonl",
            output_directory=output,
            deficits=deficits,
            excluded_windows=excluded_windows,
        )
    except (OSError, ValueError) as exc:
        print(f"packet generation failed: {exc}", file=sys.stderr)
        return 2
    print(packet)
    print(manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
