from __future__ import annotations

import ast
import unittest
from pathlib import Path

from scripts.security_scan import scan_repository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = ROOT / "src"


class RepositoryPolicyTests(unittest.TestCase):
    def test_d1_sec_01_all_git_tracked_files_are_clean(self) -> None:
        self.assertEqual(scan_repository(ROOT), ())

    def test_d1_iso_01_no_spot_bot_reference_or_import(self) -> None:
        forbidden_project_name = "Top" + "Volatile" + "Notification" + "Bot"
        for path in SOURCE_ROOT.rglob("*.py"):
            with self.subTest(path=path):
                content = path.read_text(encoding="utf-8")
                self.assertNotIn(forbidden_project_name, content)
                ast.parse(content, filename=str(path))

    def test_source_has_no_binance_credential_header_contract(self) -> None:
        forbidden_header = "X-MBX-" + "APIKEY"
        for path in SOURCE_ROOT.rglob("*.py"):
            with self.subTest(path=path):
                self.assertNotIn(forbidden_header, path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
