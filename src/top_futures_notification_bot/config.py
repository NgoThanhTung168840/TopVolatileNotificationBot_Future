"""Typed environment configuration with fail-fast validation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import PurePath
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .endpoints import BINANCE_RAPID_WS_URL, is_allowed_rapid_ws_url


class ConfigurationError(ValueError):
    """Raised when configuration cannot be parsed or violates invariants."""


def _parse_bool(name: str, value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be a boolean")


def _parse_int(name: str, value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc


def _parse_decimal(name: str, value: str) -> Decimal:
    try:
        result = Decimal(value)
    except Exception as exc:  # Decimal raises multiple implementation-specific errors.
        raise ConfigurationError(f"{name} must be a decimal") from exc
    if not result.is_finite():
        raise ConfigurationError(f"{name} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated application settings.

    Defaults are the approved design-v1 baseline. Secrets are excluded from repr.
    """

    binance_fapi_base_url: str = "https://fapi.binance.com"
    exchange_info_ttl_seconds: int = 21_600
    display_timezone: str = "Asia/Bangkok"
    report_grace_seconds: int = 10

    min_24h_quote_volume: Decimal = Decimal("20000000")
    min_5m_quote_volume: Decimal = Decimal("100000")
    min_5m_trade_count: int = 200
    max_spread_bps: Decimal = Decimal("5")
    min_candle_coverage: Decimal = Decimal("1.0")
    min_top_book_notional: Decimal = Decimal("0")
    min_opportunity_score: Decimal = Decimal("60")
    preliminary_top_n: int = 20
    top_n: int = 3

    oi_stale_tolerance_seconds: int = 90
    market_snapshot_max_age_seconds: int = 15
    http_concurrency: int = 8
    kline_batch_size: int = 25
    request_timeout_seconds: Decimal = Decimal("5")
    batch_timeout_seconds: Decimal = Decimal("50")
    max_retries: int = 2
    request_weight_headroom: Decimal = Decimal("0.25")

    dry_run: bool = True
    telegram_enabled: bool = False
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = field(default=None, repr=False)
    telegram_admin_chat_id: str | None = field(default=None, repr=False)
    admin_alert_cooldown_seconds: int = 900

    log_level: str = "INFO"
    file_log_enabled: bool = False
    operational_log_path: str = "logs/service.log"
    log_max_file_mb: int = 10
    log_backup_count: int = 3
    log_retention_days: int = 3

    rapid_move_enabled: bool = False
    rapid_move_ws_url: str = BINANCE_RAPID_WS_URL
    rapid_ws_stale_seconds: int = 10
    rapid_ws_reconnect_min_seconds: Decimal = Decimal("1")
    rapid_ws_reconnect_max_seconds: Decimal = Decimal("30")
    rapid_ws_reconnect_jitter: Decimal = Decimal("0.20")
    rapid_ws_rotation_seconds: int = 82_200
    rapid_ws_rotation_jitter_seconds: int = 300
    rapid_ws_future_tolerance_seconds: int = 5
    rapid_ws_invalid_storm_threshold: int = 20
    rapid_ws_invalid_storm_window_seconds: int = 10
    rapid_ring_item_cap: int = 120
    rapid_confirmation_timeout_seconds: int = 10
    rapid_verification_deadline_seconds: int = 8
    rapid_max_last_mark_deviation_percent: Decimal = Decimal("2")
    rapid_min_top_book_notional: Decimal = Decimal("10000")
    rapid_verification_concurrency: int = 4
    rapid_pending_queue_capacity: int = 100
    rapid_telegram_max_alerts_per_minute: int = 6

    trend_alert_enabled: bool = False
    trend_shadow_enabled: bool = False
    trend_accelerating_update_enabled: bool = False
    trend_calibration_artifact_path: str | None = None
    trend_calibration_artifact_sha256: str | None = None
    trend_verification_deadline_seconds: int = 8
    trend_verification_concurrency: int = 4
    trend_pending_queue_capacity: int = 100
    trend_telegram_max_alerts_per_minute: int = 6

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        """Build settings from an environment-like mapping."""

        defaults = cls()

        def text(name: str, default: str) -> str:
            return env.get(name, default).strip()

        def integer(name: str, default: int) -> int:
            return _parse_int(name, env.get(name, str(default)))

        def decimal(name: str, default: Decimal) -> Decimal:
            return _parse_decimal(name, env.get(name, str(default)))

        def boolean(name: str, default: bool) -> bool:
            return _parse_bool(name, env.get(name, str(default)))

        def secret(name: str) -> str | None:
            value = env.get(name)
            if value is None:
                return None
            normalized = value.strip()
            return normalized or None

        settings = cls(
            binance_fapi_base_url=text("BINANCE_FAPI_BASE_URL", defaults.binance_fapi_base_url),
            exchange_info_ttl_seconds=integer(
                "EXCHANGE_INFO_TTL_SECONDS", defaults.exchange_info_ttl_seconds
            ),
            display_timezone=text("DISPLAY_TIMEZONE", defaults.display_timezone),
            report_grace_seconds=integer("REPORT_GRACE_SECONDS", defaults.report_grace_seconds),
            min_24h_quote_volume=decimal("MIN_24H_QUOTE_VOLUME", defaults.min_24h_quote_volume),
            min_5m_quote_volume=decimal("MIN_5M_QUOTE_VOLUME", defaults.min_5m_quote_volume),
            min_5m_trade_count=integer("MIN_5M_TRADE_COUNT", defaults.min_5m_trade_count),
            max_spread_bps=decimal("MAX_SPREAD_BPS", defaults.max_spread_bps),
            min_candle_coverage=decimal("MIN_CANDLE_COVERAGE", defaults.min_candle_coverage),
            min_top_book_notional=decimal("MIN_TOP_BOOK_NOTIONAL", defaults.min_top_book_notional),
            min_opportunity_score=decimal("MIN_OPPORTUNITY_SCORE", defaults.min_opportunity_score),
            preliminary_top_n=integer("PRELIMINARY_TOP_N", defaults.preliminary_top_n),
            top_n=integer("TOP_N", defaults.top_n),
            oi_stale_tolerance_seconds=integer(
                "OI_STALE_TOLERANCE_SECONDS", defaults.oi_stale_tolerance_seconds
            ),
            market_snapshot_max_age_seconds=integer(
                "MARKET_SNAPSHOT_MAX_AGE_SECONDS", defaults.market_snapshot_max_age_seconds
            ),
            http_concurrency=integer("HTTP_CONCURRENCY", defaults.http_concurrency),
            kline_batch_size=integer("KLINE_BATCH_SIZE", defaults.kline_batch_size),
            request_timeout_seconds=decimal(
                "REQUEST_TIMEOUT_SECONDS", defaults.request_timeout_seconds
            ),
            batch_timeout_seconds=decimal("BATCH_TIMEOUT_SECONDS", defaults.batch_timeout_seconds),
            max_retries=integer("MAX_RETRIES", defaults.max_retries),
            request_weight_headroom=decimal(
                "REQUEST_WEIGHT_HEADROOM", defaults.request_weight_headroom
            ),
            dry_run=boolean("DRY_RUN", defaults.dry_run),
            telegram_enabled=boolean("TELEGRAM_ENABLED", defaults.telegram_enabled),
            telegram_bot_token=secret("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=secret("TELEGRAM_CHAT_ID"),
            telegram_admin_chat_id=secret("TELEGRAM_ADMIN_CHAT_ID"),
            admin_alert_cooldown_seconds=integer(
                "ADMIN_ALERT_COOLDOWN_SECONDS", defaults.admin_alert_cooldown_seconds
            ),
            log_level=text("LOG_LEVEL", defaults.log_level).upper(),
            file_log_enabled=boolean("FILE_LOG_ENABLED", defaults.file_log_enabled),
            operational_log_path=text("OPERATIONAL_LOG_PATH", defaults.operational_log_path),
            log_max_file_mb=integer("LOG_MAX_FILE_MB", defaults.log_max_file_mb),
            log_backup_count=integer("LOG_BACKUP_COUNT", defaults.log_backup_count),
            log_retention_days=integer("LOG_RETENTION_DAYS", defaults.log_retention_days),
            rapid_move_enabled=boolean("RAPID_MOVE_ENABLED", defaults.rapid_move_enabled),
            rapid_move_ws_url=text("RAPID_MOVE_WS_URL", defaults.rapid_move_ws_url),
            rapid_ws_stale_seconds=integer(
                "RAPID_WS_STALE_SECONDS", defaults.rapid_ws_stale_seconds
            ),
            rapid_ws_reconnect_min_seconds=decimal(
                "RAPID_WS_RECONNECT_MIN_SECONDS", defaults.rapid_ws_reconnect_min_seconds
            ),
            rapid_ws_reconnect_max_seconds=decimal(
                "RAPID_WS_RECONNECT_MAX_SECONDS", defaults.rapid_ws_reconnect_max_seconds
            ),
            rapid_ws_reconnect_jitter=decimal(
                "RAPID_WS_RECONNECT_JITTER", defaults.rapid_ws_reconnect_jitter
            ),
            rapid_ws_rotation_seconds=integer(
                "RAPID_WS_ROTATION_SECONDS", defaults.rapid_ws_rotation_seconds
            ),
            rapid_ws_rotation_jitter_seconds=integer(
                "RAPID_WS_ROTATION_JITTER_SECONDS", defaults.rapid_ws_rotation_jitter_seconds
            ),
            rapid_ws_future_tolerance_seconds=integer(
                "RAPID_WS_FUTURE_TOLERANCE_SECONDS", defaults.rapid_ws_future_tolerance_seconds
            ),
            rapid_ws_invalid_storm_threshold=integer(
                "RAPID_WS_INVALID_STORM_THRESHOLD", defaults.rapid_ws_invalid_storm_threshold
            ),
            rapid_ws_invalid_storm_window_seconds=integer(
                "RAPID_WS_INVALID_STORM_WINDOW_SECONDS",
                defaults.rapid_ws_invalid_storm_window_seconds,
            ),
            rapid_ring_item_cap=integer("RAPID_RING_ITEM_CAP", defaults.rapid_ring_item_cap),
            rapid_confirmation_timeout_seconds=integer(
                "RAPID_CONFIRMATION_TIMEOUT_SECONDS",
                defaults.rapid_confirmation_timeout_seconds,
            ),
            rapid_verification_deadline_seconds=integer(
                "RAPID_VERIFICATION_DEADLINE_SECONDS",
                defaults.rapid_verification_deadline_seconds,
            ),
            rapid_max_last_mark_deviation_percent=decimal(
                "RAPID_MOVE_MAX_LAST_MARK_DEVIATION_PERCENT",
                defaults.rapid_max_last_mark_deviation_percent,
            ),
            rapid_min_top_book_notional=decimal(
                "RAPID_MOVE_MIN_TOP_BOOK_NOTIONAL",
                defaults.rapid_min_top_book_notional,
            ),
            rapid_verification_concurrency=integer(
                "RAPID_MOVE_VERIFICATION_CONCURRENCY",
                defaults.rapid_verification_concurrency,
            ),
            rapid_pending_queue_capacity=integer(
                "RAPID_MOVE_PENDING_QUEUE_CAPACITY",
                defaults.rapid_pending_queue_capacity,
            ),
            rapid_telegram_max_alerts_per_minute=integer(
                "RAPID_MOVE_TELEGRAM_MAX_ALERTS_PER_MINUTE",
                defaults.rapid_telegram_max_alerts_per_minute,
            ),
            trend_alert_enabled=boolean("TREND_ALERT_ENABLED", defaults.trend_alert_enabled),
            trend_shadow_enabled=boolean("TREND_SHADOW_ENABLED", defaults.trend_shadow_enabled),
            trend_accelerating_update_enabled=boolean(
                "TREND_ACCELERATING_UPDATE_ENABLED", defaults.trend_accelerating_update_enabled
            ),
            trend_calibration_artifact_path=secret("TREND_CALIBRATION_ARTIFACT_PATH"),
            trend_calibration_artifact_sha256=secret("TREND_CALIBRATION_ARTIFACT_SHA256"),
            trend_verification_deadline_seconds=integer(
                "TREND_VERIFICATION_DEADLINE_SECONDS", defaults.trend_verification_deadline_seconds
            ),
            trend_verification_concurrency=integer(
                "TREND_VERIFICATION_CONCURRENCY", defaults.trend_verification_concurrency
            ),
            trend_pending_queue_capacity=integer(
                "TREND_PENDING_QUEUE_CAPACITY", defaults.trend_pending_queue_capacity
            ),
            trend_telegram_max_alerts_per_minute=integer(
                "TREND_TELEGRAM_MAX_ALERTS_PER_MINUTE",
                defaults.trend_telegram_max_alerts_per_minute,
            ),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        """Validate cross-field, security and range invariants."""

        if self.binance_fapi_base_url != "https://fapi.binance.com":
            raise ConfigurationError("BINANCE_FAPI_BASE_URL is not in the production allowlist")
        try:
            ZoneInfo(self.display_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ConfigurationError("DISPLAY_TIMEZONE is unknown") from exc

        positive_ints = {
            "EXCHANGE_INFO_TTL_SECONDS": self.exchange_info_ttl_seconds,
            "REPORT_GRACE_SECONDS": self.report_grace_seconds,
            "MIN_5M_TRADE_COUNT": self.min_5m_trade_count,
            "PRELIMINARY_TOP_N": self.preliminary_top_n,
            "TOP_N": self.top_n,
            "OI_STALE_TOLERANCE_SECONDS": self.oi_stale_tolerance_seconds,
            "MARKET_SNAPSHOT_MAX_AGE_SECONDS": self.market_snapshot_max_age_seconds,
            "HTTP_CONCURRENCY": self.http_concurrency,
            "KLINE_BATCH_SIZE": self.kline_batch_size,
            "ADMIN_ALERT_COOLDOWN_SECONDS": self.admin_alert_cooldown_seconds,
            "LOG_MAX_FILE_MB": self.log_max_file_mb,
            "LOG_BACKUP_COUNT": self.log_backup_count,
            "LOG_RETENTION_DAYS": self.log_retention_days,
            "RAPID_WS_STALE_SECONDS": self.rapid_ws_stale_seconds,
            "RAPID_WS_ROTATION_SECONDS": self.rapid_ws_rotation_seconds,
            "RAPID_WS_FUTURE_TOLERANCE_SECONDS": self.rapid_ws_future_tolerance_seconds,
            "RAPID_WS_INVALID_STORM_THRESHOLD": self.rapid_ws_invalid_storm_threshold,
            "RAPID_WS_INVALID_STORM_WINDOW_SECONDS": self.rapid_ws_invalid_storm_window_seconds,
            "RAPID_RING_ITEM_CAP": self.rapid_ring_item_cap,
            "RAPID_CONFIRMATION_TIMEOUT_SECONDS": self.rapid_confirmation_timeout_seconds,
            "RAPID_VERIFICATION_DEADLINE_SECONDS": self.rapid_verification_deadline_seconds,
            "RAPID_MOVE_VERIFICATION_CONCURRENCY": self.rapid_verification_concurrency,
            "RAPID_MOVE_PENDING_QUEUE_CAPACITY": self.rapid_pending_queue_capacity,
            "RAPID_MOVE_TELEGRAM_MAX_ALERTS_PER_MINUTE": (
                self.rapid_telegram_max_alerts_per_minute
            ),
            "TREND_VERIFICATION_DEADLINE_SECONDS": self.trend_verification_deadline_seconds,
            "TREND_VERIFICATION_CONCURRENCY": self.trend_verification_concurrency,
            "TREND_PENDING_QUEUE_CAPACITY": self.trend_pending_queue_capacity,
            "TREND_TELEGRAM_MAX_ALERTS_PER_MINUTE": self.trend_telegram_max_alerts_per_minute,
        }
        for name, int_value in positive_ints.items():
            if int_value <= 0:
                raise ConfigurationError(f"{name} must be greater than zero")
        if self.max_retries < 0:
            raise ConfigurationError("MAX_RETRIES must not be negative")
        if not is_allowed_rapid_ws_url(self.rapid_move_ws_url):
            raise ConfigurationError("RAPID_MOVE_WS_URL is not in the production allowlist")
        if self.rapid_ws_reconnect_min_seconds <= 0:
            raise ConfigurationError("RAPID_WS_RECONNECT_MIN_SECONDS must be greater than zero")
        if self.rapid_ws_reconnect_max_seconds < self.rapid_ws_reconnect_min_seconds:
            raise ConfigurationError("RAPID_WS_RECONNECT_MAX_SECONDS must be >= reconnect minimum")
        if not Decimal("0") <= self.rapid_ws_reconnect_jitter <= Decimal("1"):
            raise ConfigurationError("RAPID_WS_RECONNECT_JITTER must be in [0, 1]")
        if self.rapid_ws_rotation_seconds >= 86_400:
            raise ConfigurationError("RAPID_WS_ROTATION_SECONDS must be before 24 hours")
        if self.rapid_ws_rotation_jitter_seconds >= self.rapid_ws_rotation_seconds:
            raise ConfigurationError("RAPID_WS_ROTATION_JITTER_SECONDS must be below rotation")
        rapid_upper_bounds = {
            "RAPID_MOVE_VERIFICATION_CONCURRENCY": (
                self.rapid_verification_concurrency,
                4,
            ),
            "RAPID_MOVE_PENDING_QUEUE_CAPACITY": (self.rapid_pending_queue_capacity, 100),
            "RAPID_MOVE_TELEGRAM_MAX_ALERTS_PER_MINUTE": (
                self.rapid_telegram_max_alerts_per_minute,
                6,
            ),
        }
        for name, (value, upper_bound) in rapid_upper_bounds.items():
            if value > upper_bound:
                raise ConfigurationError(f"{name} must not exceed {upper_bound}")
        trend_upper_bounds = {
            "TREND_VERIFICATION_CONCURRENCY": (self.trend_verification_concurrency, 4),
            "TREND_PENDING_QUEUE_CAPACITY": (self.trend_pending_queue_capacity, 100),
            "TREND_TELEGRAM_MAX_ALERTS_PER_MINUTE": (self.trend_telegram_max_alerts_per_minute, 6),
        }
        for name, (value, upper_bound) in trend_upper_bounds.items():
            if value > upper_bound:
                raise ConfigurationError(f"{name} must not exceed {upper_bound}")
        if self.trend_alert_enabled:
            if (
                not self.trend_calibration_artifact_path
                or not self.trend_calibration_artifact_sha256
            ):
                raise ConfigurationError(
                    "production trend alerts require a frozen T2 artifact and hash"
                )
            digest = self.trend_calibration_artifact_sha256
            if len(digest) != 64 or any(char not in "0123456789abcdefABCDEF" for char in digest):
                raise ConfigurationError(
                    "TREND_CALIBRATION_ARTIFACT_SHA256 must be a SHA-256 hex digest"
                )
            from .trend_production import load_frozen_trend_artifact

            try:
                load_frozen_trend_artifact(self.trend_calibration_artifact_path, digest)
            except ValueError as exc:
                raise ConfigurationError(str(exc)) from exc

        nonnegative_decimals = {
            "MIN_24H_QUOTE_VOLUME": self.min_24h_quote_volume,
            "MIN_5M_QUOTE_VOLUME": self.min_5m_quote_volume,
            "MAX_SPREAD_BPS": self.max_spread_bps,
            "MIN_TOP_BOOK_NOTIONAL": self.min_top_book_notional,
            "MIN_OPPORTUNITY_SCORE": self.min_opportunity_score,
            "RAPID_MOVE_MAX_LAST_MARK_DEVIATION_PERCENT": (
                self.rapid_max_last_mark_deviation_percent
            ),
            "RAPID_MOVE_MIN_TOP_BOOK_NOTIONAL": self.rapid_min_top_book_notional,
        }
        for name, decimal_value in nonnegative_decimals.items():
            if decimal_value < 0 or not decimal_value.is_finite():
                raise ConfigurationError(f"{name} must be a non-negative finite number")

        if not Decimal("0") < self.min_candle_coverage <= Decimal("1"):
            raise ConfigurationError("MIN_CANDLE_COVERAGE must be in (0, 1]")
        if not Decimal("0") < self.request_weight_headroom < Decimal("1"):
            raise ConfigurationError("REQUEST_WEIGHT_HEADROOM must be in (0, 1)")
        if self.request_timeout_seconds <= 0:
            raise ConfigurationError("REQUEST_TIMEOUT_SECONDS must be greater than zero")
        if self.batch_timeout_seconds <= self.request_timeout_seconds:
            raise ConfigurationError(
                "BATCH_TIMEOUT_SECONDS must be greater than REQUEST_TIMEOUT_SECONDS"
            )
        if self.top_n > self.preliminary_top_n:
            raise ConfigurationError("TOP_N must not exceed PRELIMINARY_TOP_N")
        if self.min_opportunity_score > 100:
            raise ConfigurationError("MIN_OPPORTUNITY_SCORE must not exceed 100")
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigurationError("LOG_LEVEL is invalid")
        log_path = PurePath(self.operational_log_path)
        if (
            log_path.is_absolute()
            or ".." in log_path.parts
            or len(log_path.parts) != 2
            or log_path.parts[0] != "logs"
            or not log_path.name.endswith(".log")
        ):
            raise ConfigurationError("OPERATIONAL_LOG_PATH must be logs/<name>.log")
        if self.telegram_enabled and (not self.telegram_bot_token or not self.telegram_chat_id):
            raise ConfigurationError(
                "Telegram token and chat id are required when Telegram is enabled"
            )
