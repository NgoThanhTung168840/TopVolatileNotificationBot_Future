from __future__ import annotations

import logging
import unittest
from urllib.parse import quote

from top_futures_notification_bot.endpoints import (
    ALLOWED_BINANCE_PATHS,
    is_allowed_binance_url,
    is_allowed_telegram_url,
)
from top_futures_notification_bot.logging_utils import (
    RedactingFilter,
    redact_text,
    redact_value,
)


class SecurityTests(unittest.TestCase):
    def test_d1_sec_02_endpoint_allowlist(self) -> None:
        for path in ALLOWED_BINANCE_PATHS:
            with self.subTest(path=path):
                self.assertTrue(is_allowed_binance_url(f"https://fapi.binance.com{path}"))
        self.assertFalse(is_allowed_binance_url("http://fapi.binance.com/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://evil.example/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com.evil/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com:444/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/fapi/v1/time?x=1"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/fapi/v1/time#fragment"))
        self.assertFalse(is_allowed_binance_url("https://user@fapi.binance.com/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/%66api/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/fapi/v1/account"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/fapi/v1/order"))
        self.assertTrue(
            is_allowed_telegram_url(
                "https://api.telegram.org/bot123456789:abcdefghijklmnopqrstuvwxyz/sendMessage"
            )
        )
        self.assertFalse(
            is_allowed_telegram_url(
                "https://api.telegram.org:444/bot123456789:abcdefghijklmnopqrstuvwxyz/sendMessage"
            )
        )
        self.assertFalse(
            is_allowed_telegram_url(
                "https://api.telegram.org/bot123456789:abcdefghijklmnopqrstuvwxyz/sendMessage?x=1"
            )
        )
        self.assertFalse(is_allowed_telegram_url("https://api.telegram.org/botbad/sendMessage"))

    def test_d1_sec_01_explicit_and_shaped_secret_redaction(self) -> None:
        token = "123456789:abcdefghijklmnopqrstuvwxyz"
        chat_id = "-1001234567890"
        text = f"token={token} chat={chat_id} https://api.telegram.org/bot{token}/sendMessage"
        redacted = redact_text(text, (token, chat_id))
        self.assertNotIn(token, redacted)
        self.assertNotIn(chat_id, redacted)
        self.assertIn("<redacted>", redacted)
        self.assertNotIn(token, redact_text(f"token={quote(token, safe='')}"))

    def test_nested_sensitive_keys_and_values_are_redacted(self) -> None:
        token = "123456789:abcdefghijklmnopqrstuvwxyz"
        structured = {
            "payload": [
                {"telegram_bot_token": token, "nested": {"chat_id": "-100123"}},
                f"Authorization contains {token}",
            ],
            "authorization": "Bearer secret",
        }
        redacted = redact_value(structured, (token, "-100123"))
        rendered = repr(redacted)
        self.assertNotIn(token, rendered)
        self.assertNotIn("-100123", rendered)
        self.assertNotIn("Bearer secret", rendered)

    def test_exception_text_is_redacted(self) -> None:
        token = "123456789:abcdefghijklmnopqrstuvwxyz"
        try:
            raise RuntimeError(f"failed URL /bot{token}/sendMessage")
        except RuntimeError:
            import sys

            exc_info = sys.exc_info()
        record = logging.LogRecord(
            "test", logging.ERROR, __file__, 1, "request failed", (), exc_info
        )
        self.assertTrue(RedactingFilter((token,)).filter(record))
        self.assertIsNone(record.exc_info)
        self.assertIsNotNone(record.exc_text)
        self.assertNotIn(token, record.exc_text or "")

    def test_redacting_filter_cleans_arguments(self) -> None:
        secret = "very-secret"
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "value=%s", (secret,), None)
        self.assertTrue(RedactingFilter((secret,)).filter(record))
        self.assertNotIn(secret, str(record.args))


if __name__ == "__main__":
    unittest.main()
