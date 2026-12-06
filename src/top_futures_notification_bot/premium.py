"""All-symbol premium-index acquisition and validation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from .binance_http import BatchDeadline, BinanceHttpClient, ContractError
from .domain import DomainValidationError, ReasonCode, parse_decimal, parse_timestamp_ms

HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class PremiumSnapshot:
    symbol: str
    mark_price: Decimal
    index_price: Decimal
    funding_rate_percent: Decimal
    basis_percent: Decimal
    exchange_time_ms: int
    next_funding_time_ms: int = 0
    funding_interval_hours: int = 8


@dataclass(frozen=True, slots=True)
class PremiumGateResult:
    eligible: Mapping[str, PremiumSnapshot]
    rejected: Mapping[str, ReasonCode]


def parse_and_gate_premiums(
    payload: Any,
    *,
    symbols: Iterable[str],
    reference_time_ms: int,
    maximum_age_ms: int,
    funding_intervals: Mapping[str, int] | None = None,
) -> PremiumGateResult:
    if maximum_age_ms < 0:
        raise ValueError("premium maximum age must be non-negative")
    if not isinstance(payload, list):
        raise ContractError("premiumIndex response must be an array")
    wanted = frozenset(symbols)
    seen: set[str] = set()
    eligible: dict[str, PremiumSnapshot] = {}
    rejected: dict[str, ReasonCode] = {}
    for raw in payload:
        if not isinstance(raw, dict) or not isinstance(raw.get("symbol"), str):
            continue
        symbol = raw["symbol"]
        if symbol not in wanted:
            continue
        if symbol in seen:
            raise ContractError("premiumIndex contains duplicate requested symbol")
        seen.add(symbol)
        try:
            mark = parse_decimal(raw.get("markPrice"), field_name="markPrice")
            index = parse_decimal(raw.get("indexPrice"), field_name="indexPrice")
            funding = parse_decimal(raw.get("lastFundingRate"), field_name="lastFundingRate")
            timestamp = parse_timestamp_ms(raw.get("time"), field_name="premium.time")
            next_raw = raw.get("nextFundingTime")
            next_funding = (
                0
                if next_raw is None
                else parse_timestamp_ms(next_raw, field_name="premium.nextFundingTime")
            )
        except DomainValidationError:
            rejected[symbol] = ReasonCode.INVALID_MARK_OR_INDEX
            continue
        if mark <= 0 or index <= 0:
            rejected[symbol] = ReasonCode.INVALID_MARK_OR_INDEX
            continue
        age = reference_time_ms - timestamp
        if age < 0 or age > maximum_age_ms:
            rejected[symbol] = ReasonCode.STALE_PREMIUM
            continue
        eligible[symbol] = PremiumSnapshot(
            symbol,
            mark,
            index,
            funding * HUNDRED,
            (mark - index) / index * HUNDRED,
            timestamp,
            next_funding,
            (funding_intervals or {}).get(symbol, 8),
        )
    for symbol in wanted.difference(seen):
        rejected[symbol] = ReasonCode.MISSING_PREMIUM
    return PremiumGateResult(MappingProxyType(eligible), MappingProxyType(rejected))


def parse_funding_intervals(payload: Any) -> Mapping[str, int]:
    """Parse Binance interval overrides; symbols absent from this feed use 8h."""

    if not isinstance(payload, list):
        raise ContractError("fundingInfo response must be an array")
    result: dict[str, int] = {}
    for raw in payload:
        if not isinstance(raw, dict):
            raise ContractError("fundingInfo record must be an object")
        symbol, interval = raw.get("symbol"), raw.get("fundingIntervalHours")
        if (
            not isinstance(symbol, str)
            or not symbol.isupper()
            or isinstance(interval, bool)
            or not isinstance(interval, int)
            or not 1 <= interval <= 24
            or symbol in result
        ):
            raise ContractError("fundingInfo record is invalid")
        result[symbol] = interval
    return MappingProxyType(result)


async def fetch_and_gate_premiums(
    *,
    client: BinanceHttpClient,
    symbols: Iterable[str],
    reference_time_ms: int,
    maximum_age_ms: int,
    deadline: BatchDeadline,
) -> PremiumGateResult:
    payload = await client.get_json(
        "/fapi/v1/premiumIndex", documented_weight=10, params=None, deadline=deadline
    )
    return parse_and_gate_premiums(
        payload,
        symbols=symbols,
        reference_time_ms=reference_time_ms,
        maximum_age_ms=maximum_age_ms,
    )
