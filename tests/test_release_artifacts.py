from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReleaseArtifactTests(unittest.TestCase):
    def test_d8_release_artifacts_and_no_go_are_explicit(self) -> None:
        required = (
            "Dockerfile",
            "LICENSE",
            "CHANGELOG.md",
            "deploy/top-futures-notification-bot.service",
            "docs/09-release-acceptance.md",
            "scripts/release_smoke.py",
            "scripts/generate_sbom.py",
        )
        self.assertTrue(all((ROOT / path).is_file() for path in required))
        acceptance = (ROOT / "docs/09-release-acceptance.md").read_text(encoding="utf-8")
        self.assertIn("NO-GO", acceptance)
        self.assertIn("3\N{EN DASH}7 day", acceptance)

    def test_d8_fixture_smoke_is_reproducible_and_read_only(self) -> None:
        result = subprocess.run(
            [sys.executable, "scripts/release_smoke.py"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn('"mode": "fixture"', result.stdout)
        self.assertIn('"account_or_order_calls": 0', result.stdout)
