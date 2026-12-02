from __future__ import annotations

import unittest
from decimal import Decimal

from top_futures_notification_bot.config import ConfigurationError, Settings


class SettingsTests(unittest.TestCase):
    def test_operational_log_path_is_bounded(self) -> None:
        self.assertEqual(Settings.from_env({}).operational_log_path, "logs/service.log")
        for invalid in ("service.log", "../service.log", "logs/sub/service.log", "C:/logs/x.log"):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigurationError):
                Settings.from_env({"OPERATIONAL_LOG_PATH": invalid})
        configured = Settings.from_env(
            {"FILE_LOG_ENABLED": "true", "OPERATIONAL_LOG_PATH": "logs/ops.log"}
        )
        self.assertTrue(configured.file_log_enabled)
        self.assertEqual(configured.operational_log_path, "logs/ops.log")

    def test_d1_cfg_01_approved_defaults(self) -> None:
        settings = Settings.from_env({})
        self.assertEqual(settings.min_24h_quote_volume, Decimal("20000000"))
        self.assertEqual(settings.min_5m_quote_volume, Decimal("100000"))
        self.assertEqual(settings.min_5m_trade_count, 200)
        self.assertEqual(settings.max_spread_bps, Decimal("5"))
        self.assertEqual(settings.min_candle_coverage, Decimal("1.0"))
        self.assertEqual(settings.min_top_book_notional, Decimal("0"))
        self.assertEqual(settings.min_opportunity_score, Decimal("60"))
        self.assertEqual(settings.preliminary_top_n, 20)
        self.assertEqual(settings.top_n, 3)
        self.assertEqual(settings.report_grace_seconds, 10)
        self.assertEqual(settings.oi_stale_tolerance_seconds, 90)
        self.assertEqual(settings.market_snapshot_max_age_seconds, 15)
        self.assertEqual(settings.http_concurrency, 8)
        self.assertEqual(settings.kline_batch_size, 25)
        self.assertEqual(settings.request_timeout_seconds, Decimal("5"))
        self.assertEqual(settings.batch_timeout_seconds, Decimal("50"))
        self.assertEqual(settings.max_retries, 2)
        self.assertEqual(settings.request_weight_headroom, Decimal("0.25"))
        self.assertEqual(settings.exchange_info_ttl_seconds, 21_600)
        self.assertEqual(settings.admin_alert_cooldown_seconds, 900)
        self.assertEqual(settings.log_max_file_mb, 10)
        self.assertEqual(settings.log_backup_count, 3)
        self.assertEqual(settings.log_retention_days, 3)
        self.assertEqual(settings.display_timezone, "Asia/Bangkok")
        self.assertEqual(settings.binance_fapi_base_url, "https://fapi.binance.com")
        self.assertTrue(settings.dry_run)
        self.assertFalse(settings.telegram_enabled)
        self.assertFalse(settings.file_log_enabled)

    def test_d1_cfg_02_invalid_ranges_fail_fast(self) -> None:
        invalid_envs = (
            {"MIN_24H_QUOTE_VOLUME": "-1"},
            {"TOP_N": "21", "PRELIMINARY_TOP_N": "20"},
            {"DISPLAY_TIMEZONE": "Not/AZone"},
            {"REQUEST_TIMEOUT_SECONDS": "0"},
            {"BATCH_TIMEOUT_SECONDS": "5", "REQUEST_TIMEOUT_SECONDS": "5"},
            {"MIN_CANDLE_COVERAGE": "1.1"},
            {"REQUEST_WEIGHT_HEADROOM": "1"},
            {"MIN_24H_QUOTE_VOLUME": "NaN"},
            {"MIN_5M_QUOTE_VOLUME": "Infinity"},
            {"TOP_N": "not-an-int"},
            {"TELEGRAM_ENABLED": "perhaps"},
            {"BINANCE_FAPI_BASE_URL": "https://fapi.binance.com.evil.example"},
        )
        for env in invalid_envs:
            with self.subTest(env=env), self.assertRaises(ConfigurationError):
                Settings.from_env(env)

    def test_d1_cfg_03_telegram_secrets_required_when_live(self) -> None:
        with self.assertRaises(ConfigurationError):
            Settings.from_env({"TELEGRAM_ENABLED": "true"})
        with self.assertRaises(ConfigurationError):
            Settings.from_env(
                {
                    "TELEGRAM_ENABLED": "true",
                    "TELEGRAM_BOT_TOKEN": "   ",
                    "TELEGRAM_CHAT_ID": "   ",
                }
            )

        settings = Settings.from_env(
            {
                "TELEGRAM_ENABLED": "true",
                "DRY_RUN": "false",
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_CHAT_ID": "test-chat",
            }
        )
        self.assertNotIn("test-token", repr(settings))
        self.assertNotIn("test-chat", repr(settings))


if __name__ == "__main__":
    unittest.main()
