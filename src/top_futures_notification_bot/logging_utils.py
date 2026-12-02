"""Structured logging helpers that redact known secrets and token-shaped data."""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Iterable, Mapping, Sequence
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
