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
        )
    for symbol in wanted.difference(seen):
        rejected[symbol] = ReasonCode.MISSING_PREMIUM
    return PremiumGateResult(MappingProxyType(eligible), MappingProxyType(rejected))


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
