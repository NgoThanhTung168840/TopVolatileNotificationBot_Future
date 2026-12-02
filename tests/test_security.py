from __future__ import annotations

import logging
import unittest

from top_futures_notification_bot.endpoints import (
    ALLOWED_BINANCE_PATHS,
    is_allowed_binance_url,
    is_allowed_telegram_url,
)
from top_futures_notification_bot.logging_utils import RedactingFilter, redact_text


class SecurityTests(unittest.TestCase):
    def test_d1_sec_02_endpoint_allowlist(self) -> None:
        for path in ALLOWED_BINANCE_PATHS:
            with self.subTest(path=path):
                self.assertTrue(is_allowed_binance_url(f"https://fapi.binance.com{path}"))
        self.assertFalse(is_allowed_binance_url("http://fapi.binance.com/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://evil.example/fapi/v1/time"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/fapi/v1/account"))
        self.assertFalse(is_allowed_binance_url("https://fapi.binance.com/fapi/v1/order"))
        self.assertTrue(
            is_allowed_telegram_url(
                "https://api.telegram.org/bot123456789:abcdefghijklmnopqrstuvwxyz/sendMessage"
            )
        )

    def test_d1_sec_01_explicit_and_shaped_secret_redaction(self) -> None:
        token = "123456789:abcdefghijklmnopqrstuvwxyz"
        chat_id = "-1001234567890"
        text = f"token={token} chat={chat_id} https://api.telegram.org/bot{token}/sendMessage"
        redacted = redact_text(text, (token, chat_id))
        self.assertNotIn(token, redacted)
        self.assertNotIn(chat_id, redacted)
        self.assertIn("<redacted>", redacted)

    def test_redacting_filter_cleans_arguments(self) -> None:
        secret = "very-secret"
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "value=%s", (secret,), None)
        self.assertTrue(RedactingFilter((secret,)).filter(record))
        self.assertNotIn(secret, str(record.args))


if __name__ == "__main__":
    unittest.main()
