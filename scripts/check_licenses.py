"""Fail-closed policy for pip-licenses JSON output."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ALLOWED = (
    "MIT",
    "BSD",
    "Apache",
    "ISC",
    "PSF",
    "Mozilla Public License 2.0",
    "MPL-2.0",
    "Python Software Foundation",
    "LicenseRef-Proprietary",
)
DENIED = ("GPL", "AGPL", "UNKNOWN", "UNLICENSED")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    payload = json.loads(args.report.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not payload:
        raise SystemExit("license report is empty or invalid")
    failures = []
    for row in payload:
        if not isinstance(row, dict) or not isinstance(row.get("License"), str):
            failures.append("<malformed>")
            continue
        license_text = row["License"].strip()
        upper = license_text.upper()
        if not license_text or any(item in upper for item in DENIED):
            failures.append(str(row.get("Name", "<unknown>")))
        elif not any(item.upper() in upper for item in ALLOWED):
            failures.append(str(row.get("Name", "<unknown>")) + ":" + license_text)
    if failures:
        raise SystemExit("disallowed or unreviewed licenses: " + ", ".join(sorted(failures)))
    print(f"license_policy_passed packages={len(payload)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
