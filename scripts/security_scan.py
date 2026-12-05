"""Scan every Git-tracked text file for credentials and forbidden API contracts."""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Only known binary formats may be skipped. Source, tests, docs, examples and CI are all scanned.
BINARY_SUFFIX_ALLOWLIST = frozenset({".gif", ".ico", ".jpeg", ".jpg", ".pdf", ".png"})


@dataclass(frozen=True, slots=True)
class Finding:
    path: Path
    rule: str
    line: int


RULES = {
    "telegram_bot_token": re.compile(r"(?<![A-Za-z0-9_-])\d{6,12}:[A-Za-z0-9_-]{20,}"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "aws_access_key": re.compile(r"(?<![A-Z0-9])AKIA[A-Z0-9]{16}(?![A-Z0-9])"),
    "binance_credential_header": re.compile("X-MBX-" + "APIKEY", re.IGNORECASE),
    "binance_account_or_order_endpoint": re.compile(
        r"/fapi/v\d+/(?:" + "account|" + "order" + r")(?:\b|/)"
    ),
    "populated_secret_env": re.compile(
        r"^(?:TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|TELEGRAM_ADMIN_CHAT_ID)[ \t]*=[ \t]*\S+",
        re.MULTILINE,
    ),
}


def tracked_files(root: Path) -> tuple[Path, ...]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    return tuple(root / item.decode("utf-8") for item in result.stdout.split(b"\0") if item)


def scan_repository(root: Path) -> tuple[Finding, ...]:
    findings: list[Finding] = []
    for path in tracked_files(root):
        if not path.is_file() or path.suffix.lower() in BINARY_SUFFIX_ALLOWLIST:
            continue
        content = path.read_text(encoding="utf-8")
        for rule, pattern in RULES.items():
            for match in pattern.finditer(content):
                line = content.count("\n", 0, match.start()) + 1
                findings.append(Finding(path.relative_to(root), rule, line))
    return tuple(findings)


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    findings = scan_repository(root)
    for finding in findings:
        print(f"{finding.path}:{finding.line}: {finding.rule}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
