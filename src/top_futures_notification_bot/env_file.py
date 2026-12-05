"""Minimal, non-executing loader for local ``.env`` configuration."""

from __future__ import annotations

import os
import re
from collections.abc import MutableMapping
from pathlib import Path

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
_MAX_ENV_FILE_BYTES = 64 * 1024


class EnvFileError(ValueError):
    """Raised when an environment file cannot be loaded safely."""


def _parse_value(raw_value: str, line_number: int) -> str:
    value = raw_value.strip()
    if not value:
        return ""
    if value[0] in {'"', "'"}:
        if len(value) < 2 or value[-1] != value[0]:
            raise EnvFileError(f"invalid quoted value at line {line_number}")
        return value[1:-1]
    return value


def load_env_file(
    environ: MutableMapping[str, str] | None = None,
    path: Path | None = None,
) -> Path | None:
    """Load a dotenv file without interpolation or shell evaluation.

    Existing process environment values take precedence. When ``path`` is not
    provided, ``TOP_FUTURES_ENV_FILE`` may select a file; otherwise ``.env`` in
    the current working directory is used. A missing default ``.env`` is valid.
    """

    target = os.environ if environ is None else environ
    configured_path = target.get("TOP_FUTURES_ENV_FILE", "").strip()
    explicit = path is not None or bool(configured_path)
    env_path = path or (Path(configured_path) if configured_path else Path.cwd() / ".env")

    if not env_path.exists():
        if explicit:
            raise EnvFileError("configured environment file does not exist")
        return None
    if not env_path.is_file():
        raise EnvFileError("configured environment path is not a file")
    if env_path.stat().st_size > _MAX_ENV_FILE_BYTES:
        raise EnvFileError("environment file exceeds the 64 KiB safety limit")

    try:
        content = env_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise EnvFileError("environment file could not be read") from exc

    parsed: dict[str, str] = {}
    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise EnvFileError(f"expected NAME=VALUE at line {line_number}")
        name, raw_value = line.split("=", 1)
        name = name.strip()
        if not _ENV_NAME.fullmatch(name):
            raise EnvFileError(f"invalid variable name at line {line_number}")
        if name in parsed:
            raise EnvFileError(f"duplicate variable at line {line_number}")
        parsed[name] = _parse_value(raw_value, line_number)

    for name, value in parsed.items():
        target.setdefault(name, value)
    return env_path.resolve()
