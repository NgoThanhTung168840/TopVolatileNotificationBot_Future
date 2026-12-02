"""Structured logging helpers that redact known secrets and token-shaped data."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

_BOT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])\d{6,12}:[A-Za-z0-9_-]{20,}")
_BOT_URL_RE = re.compile(r"(/bot)[^/\s]+(/)", re.IGNORECASE)


def redact_text(value: object, secrets: Iterable[str] = ()) -> str:
    """Return a display-safe string with explicit and token-shaped secrets removed."""

    rendered = str(value)
    for secret in secrets:
        if secret:
            rendered = rendered.replace(secret, "<redacted>")
    rendered = _BOT_TOKEN_RE.sub("<redacted>", rendered)
    return _BOT_URL_RE.sub(r"\1<redacted>\2", rendered)


class RedactingFilter(logging.Filter):
    """Logging filter that redacts messages and arguments before formatting."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in secrets if secret)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.msg, self._secrets)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    key: redact_text(value, self._secrets) for key, value in record.args.items()
                }
            else:
                record.args = tuple(redact_text(value, self._secrets) for value in record.args)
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
