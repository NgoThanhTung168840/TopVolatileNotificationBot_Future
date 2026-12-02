"""Structured logging helpers that redact known secrets and token-shaped data."""

from __future__ import annotations

import logging
import re
import time
import traceback
from collections.abc import Iterable, Mapping, Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

_BOT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])\d{6,12}:[A-Za-z0-9_-]{20,}")
_ENCODED_BOT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])\d{6,12}%3A[A-Za-z0-9_-]{20,}", re.IGNORECASE
)
_BOT_URL_RE = re.compile(r"(/bot)[^/\s]+(/)", re.IGNORECASE)
_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "bot_token",
        "chat_id",
        "password",
        "secret",
        "telegram_admin_chat_id",
        "telegram_bot_token",
        "telegram_chat_id",
        "token",
    }
)


def _normalized_key(value: object) -> str:
    return str(value).strip().lower().replace("-", "_")


def redact_text(value: object, secrets: Iterable[str] = ()) -> str:
    """Return a display-safe string with explicit and token-shaped secrets removed."""

    rendered = str(value)
    for secret in secrets:
        if secret:
            for representation in {secret, quote(secret, safe=""), quote_plus(secret, safe="")}:
                rendered = rendered.replace(representation, "<redacted>")
    rendered = _BOT_TOKEN_RE.sub("<redacted>", rendered)
    rendered = _ENCODED_BOT_TOKEN_RE.sub("<redacted>", rendered)
    return _BOT_URL_RE.sub(r"\1<redacted>\2", rendered)


def redact_value(value: Any, secrets: Iterable[str] = ()) -> Any:
    """Recursively redact structured values while preserving useful shape."""

    secret_tuple = tuple(secrets)
    if isinstance(value, Mapping):
        redacted: dict[Any, Any] = {}
        for key, nested in value.items():
            if _normalized_key(key) in _SENSITIVE_KEYS:
                redacted[key] = "<redacted>"
            else:
                redacted[key] = redact_value(nested, secret_tuple)
        return redacted
    if isinstance(value, tuple):
        return tuple(redact_value(item, secret_tuple) for item in value)
    if isinstance(value, list):
        return [redact_value(item, secret_tuple) for item in value]
    if isinstance(value, set):
        return {redact_value(item, secret_tuple) for item in value}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [redact_value(item, secret_tuple) for item in value]
    if isinstance(value, str):
        return redact_text(value, secret_tuple)
    return value


class RedactingFilter(logging.Filter):
    """Logging filter that redacts messages, arguments and exception text."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in secrets if secret)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_value(record.msg, self._secrets)
        if record.args:
            record.args = redact_value(record.args, self._secrets)
        if record.exc_info:
            formatted = "".join(traceback.format_exception(*record.exc_info))
            record.exc_text = redact_text(formatted, self._secrets)
            record.exc_info = None
        if record.stack_info:
            record.stack_info = redact_text(record.stack_info, self._secrets)
        return True


def configure_logging(level: str, secrets: Iterable[str] = ()) -> logging.Logger:
    """Create the application logger without file persistence in the baseline."""

    logger = logging.getLogger("top_futures_notification_bot")
    logger.handlers.clear()
    logger.setLevel(level)
    logger.propagate = False
    handler = logging.StreamHandler()
    handler.addFilter(RedactingFilter(secrets))
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def add_rotating_file_handler(
    logger: logging.Logger,
    *,
    path: Path,
    max_file_mb: int,
    backup_count: int,
    retention_days: int,
    secrets: Iterable[str] = (),
    epoch_seconds: float | None = None,
) -> None:
    """Attach bounded operational logging and prune only this log's numbered siblings."""
    if max_file_mb <= 0 or backup_count <= 0 or retention_days <= 0:
        raise ValueError("file log limits must be positive")
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path, maxBytes=max_file_mb * 1024 * 1024, backupCount=backup_count, encoding="utf-8"
    )
    handler.addFilter(RedactingFilter(secrets))
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    cutoff = (time.time() if epoch_seconds is None else epoch_seconds) - retention_days * 86_400
    for candidate in path.parent.glob(f"{path.name}.*"):
        suffix = candidate.name.removeprefix(path.name + ".")
        if suffix.isdigit() and candidate.stat().st_mtime < cutoff:
            candidate.unlink()
