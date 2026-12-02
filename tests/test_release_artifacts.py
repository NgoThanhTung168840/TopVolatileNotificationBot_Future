from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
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
            "deploy/README.md",
            "deploy/top-futures-notification-bot.env.example",
            "docs/09-release-acceptance.md",
            "scripts/release_smoke.py",
            "scripts/check_licenses.py",
            "requirements-runtime.lock",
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

    def test_d8_deployment_is_nonroot_writable_and_health_checked(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER bot", dockerfile)
        self.assertRegex(
            dockerfile.splitlines()[0], r"^FROM python:3\.12\.16-slim@sha256:[0-9a-f]{64}"
        )
        self.assertIn('VOLUME ["/app/logs"]', dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)
        self.assertIn("--require-hashes -r requirements-runtime.lock", dockerfile)
        self.assertIn("--no-deps .", dockerfile)
        unit = (ROOT / "deploy/top-futures-notification-bot.service").read_text(encoding="utf-8")
        self.assertIn("User=topfutures", unit)
        self.assertIn("ExecStartPre=", unit)
        self.assertIn("ReadWritePaths=/opt/top-futures-notification-bot/logs", unit)

    def test_d8_cyclonedx_artifact_is_standard_and_transitive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            sbom = Path(directory) / "sbom.cdx.json"
            adjacent = Path(sys.executable).with_name(
                "cyclonedx-py.exe" if sys.platform == "win32" else "cyclonedx-py"
            )
            discovered = shutil.which("cyclonedx-py")
            cyclonedx = Path(discovered) if discovered else adjacent
            self.assertTrue(cyclonedx.is_file(), f"cyclonedx-py not found: {cyclonedx}")
            subprocess.run(
                [
                    str(cyclonedx),
                    "environment",
                    "--output-format",
                    "JSON",
                    "--output-file",
                    str(sbom),
                ],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            payload = json.loads(sbom.read_text(encoding="utf-8"))
        self.assertEqual(payload["bomFormat"], "CycloneDX")
        self.assertIn(payload["specVersion"], {"1.5", "1.6", "1.7"})
        components = payload["components"]
        self.assertGreater(len(components), 10)
        names = {component["name"].lower() for component in components}
        self.assertIn("httpx", names)
        self.assertIn("httpcore", names)
