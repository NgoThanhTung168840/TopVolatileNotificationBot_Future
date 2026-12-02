"""Emit a minimal dependency inventory without network access."""

from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path


def main() -> int:
    names = ("httpx", "tzdata")
    packages = []
    for name in names:
        try:
            version = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            version = "not-installed"
        packages.append({"name": name, "version": version})
    output = {
        "bomFormat": "CycloneDX-lite",
        "project": "top-futures-notification-bot",
        "components": packages,
    }
    Path("dist").mkdir(exist_ok=True)
    Path("dist/sbom.json").write_text(
        json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
