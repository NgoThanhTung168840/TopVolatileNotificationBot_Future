"""Core domain primitives shared by later implementation waves."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum


class DomainValidationError(ValueError):
    """Raised when external data cannot be normalized safely."""


MIN_BINANCE_TIMESTAMP_MS = 946_684_800_000
MAX_BINANCE_TIMESTAMP_MS = 4_102_444_800_000
_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


def parse_decimal(value: object, *, field_name: str) -> Decimal:
    """Parse a finite Decimal without silently accepting binary floats or booleans."""

    if value is None or isinstance(value, (bool, float)):
        raise DomainValidationError(f"{field_name} must be a finite decimal value")
    if not isinstance(value, (str, int, Decimal)):
        raise DomainValidationError(f"{field_name} has an unsupported type")
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized or _PLAIN_DECIMAL_RE.fullmatch(normalized) is None:
            raise DomainValidationError(
                f"{field_name} must use plain decimal notation without separators or exponents"
            )
        value = normalized
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise DomainValidationError(f"{field_name} must be a finite decimal value") from exc
    if not result.is_finite():
        raise DomainValidationError(f"{field_name} must be finite")
    return result


def parse_timestamp_ms(value: object, *, field_name: str) -> int:
    """Parse a positive integer UTC timestamp in milliseconds."""

    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not MIN_BINANCE_TIMESTAMP_MS <= value < MAX_BINANCE_TIMESTAMP_MS
    ):
        raise DomainValidationError(
            f"{field_name} must be a plausible Binance timestamp in milliseconds"
        )
    return value


class ReasonCode(StrEnum):
    """Stable machine-readable rejection and failure taxonomy."""

    NON_USDT = "NON_USDT"
    NON_PERPETUAL = "NON_PERPETUAL"
    NOT_TRADING = "NOT_TRADING"
    LOW_24H_QUOTE_VOLUME = "LOW_24H_QUOTE_VOLUME"
    MISSING_24H_TICKER = "MISSING_24H_TICKER"
    KLINE_REQUEST_FAILED = "KLINE_REQUEST_FAILED"
    INSUFFICIENT_CANDLE_HISTORY = "INSUFFICIENT_CANDLE_HISTORY"
    CANDLE_GAP = "CANDLE_GAP"
    DUPLICATE_OPEN_TIME = "DUPLICATE_OPEN_TIME"
    FUTURE_OR_OPEN_CANDLE = "FUTURE_OR_OPEN_CANDLE"
    INVALID_OHLC = "INVALID_OHLC"
    INVALID_LOW = "INVALID_LOW"
    INVALID_POSITION = "INVALID_POSITION"
    LOW_5M_QUOTE_VOLUME = "LOW_5M_QUOTE_VOLUME"
    LOW_5M_TRADE_COUNT = "LOW_5M_TRADE_COUNT"
    INVALID_BASELINE = "INVALID_BASELINE"
    MISSING_BOOK = "MISSING_BOOK"
    STALE_BOOK = "STALE_BOOK"
    INVALID_BOOK = "INVALID_BOOK"
    SPREAD_TOO_WIDE = "SPREAD_TOO_WIDE"
    LOW_TOP_BOOK_NOTIONAL = "LOW_TOP_BOOK_NOTIONAL"
    MISSING_PREMIUM = "MISSING_PREMIUM"
    STALE_PREMIUM = "STALE_PREMIUM"
    INVALID_MARK_OR_INDEX = "INVALID_MARK_OR_INDEX"
    MISSING_OI_PRIOR = "MISSING_OI_PRIOR"
    MISSING_OI_CURRENT = "MISSING_OI_CURRENT"
    STALE_OI = "STALE_OI"
    MISALIGNED_OI = "MISALIGNED_OI"
    DUPLICATE_OI_TIMESTAMP = "DUPLICATE_OI_TIMESTAMP"
    INVALID_OI_PRIOR = "INVALID_OI_PRIOR"
    BELOW_MIN_OPPORTUNITY_SCORE = "BELOW_MIN_OPPORTUNITY_SCORE"
    CORE_DEPENDENCY_FAILED = "CORE_DEPENDENCY_FAILED"
    KLINE_COVERAGE_BELOW_90 = "KLINE_COVERAGE_BELOW_90"
    RATE_LIMITED = "RATE_LIMITED"
    BANNED_418 = "BANNED_418"
    BATCH_DEADLINE = "BATCH_DEADLINE"
    TELEGRAM_FAILED = "TELEGRAM_FAILED"
    RAPID_INVALID_FRAME = "RAPID_INVALID_FRAME"
    RAPID_INVALID_RECORD = "RAPID_INVALID_RECORD"
    RAPID_UNKNOWN_SYMBOL = "RAPID_UNKNOWN_SYMBOL"
    RAPID_INVALID_PRICE = "RAPID_INVALID_PRICE"
    RAPID_INVALID_EVENT_TIME = "RAPID_INVALID_EVENT_TIME"
    RAPID_DUPLICATE_EVENT = "RAPID_DUPLICATE_EVENT"
    RAPID_OUT_OF_ORDER = "RAPID_OUT_OF_ORDER"
    RAPID_FUTURE_EVENT = "RAPID_FUTURE_EVENT"
    RAPID_WS_STALE = "RAPID_WS_STALE"
    RAPID_INVALID_STORM = "RAPID_INVALID_STORM"
    RAPID_WS_REMOTE_ERROR = "RAPID_WS_REMOTE_ERROR"
    RAPID_WARMING_UP = "RAPID_WARMING_UP"
    RAPID_REFERENCE_MISSING = "RAPID_REFERENCE_MISSING"
    RAPID_BELOW_THRESHOLD = "RAPID_BELOW_THRESHOLD"
    RAPID_CONFIRMATION_RESET = "RAPID_CONFIRMATION_RESET"
    RAPID_CONFIRMATION_TIMEOUT = "RAPID_CONFIRMATION_TIMEOUT"
    RAPID_COALESCED = "RAPID_COALESCED"
    RAPID_QUEUE_FULL = "RAPID_QUEUE_FULL"
    RAPID_EVICTED_FOR_CRITICAL = "RAPID_EVICTED_FOR_CRITICAL"
    RAPID_SYMBOL_OUT_OF_SCOPE = "RAPID_SYMBOL_OUT_OF_SCOPE"
    RAPID_STALE_BOOK = "RAPID_STALE_BOOK"
    RAPID_SPREAD_TOO_WIDE = "RAPID_SPREAD_TOO_WIDE"
    RAPID_LOW_TOP_BOOK_NOTIONAL = "RAPID_LOW_TOP_BOOK_NOTIONAL"
    RAPID_STALE_MARK = "RAPID_STALE_MARK"
    RAPID_LAST_MARK_DIVERGENCE = "RAPID_LAST_MARK_DIVERGENCE"
    RAPID_VERIFY_TIMEOUT = "RAPID_VERIFY_TIMEOUT"
    RAPID_RATE_LIMITED = "RAPID_RATE_LIMITED"
    RAPID_BANNED_418 = "RAPID_BANNED_418"
    RAPID_SCHEMA_MISMATCH = "RAPID_SCHEMA_MISMATCH"
    RAPID_GLOBAL_RATE_CAP = "RAPID_GLOBAL_RATE_CAP"
    RAPID_TELEGRAM_FAILED = "RAPID_TELEGRAM_FAILED"
    RAPID_STALE_PROJECTION = "RAPID_STALE_PROJECTION"


@dataclass(frozen=True, slots=True)
class Result[T]:
    """Explicit success/failure value without null-as-error ambiguity."""

    value: T | None = None
    reason: ReasonCode | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        has_value = self.value is not None
        has_reason = self.reason is not None
        if has_value == has_reason:
            raise ValueError("Result must contain exactly one of value or reason")

    @property
    def is_success(self) -> bool:
        return self.reason is None

    @classmethod
    def success(cls, value: T) -> Result[T]:
        return cls(value=value)

    @classmethod
    def failure(cls, reason: ReasonCode, detail: str | None = None) -> Result[T]:
        return cls(reason=reason, detail=detail)
