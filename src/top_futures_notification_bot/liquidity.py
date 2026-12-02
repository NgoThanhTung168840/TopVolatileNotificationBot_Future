"""24-hour ticker contract and absolute liquidity gate."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from .binance_http import ContractError
from .domain import DomainValidationError, parse_decimal, parse_timestamp_ms
from .universe import SymbolSpec


@dataclass(frozen=True, slots=True)
class Ticker24h:
    symbol: str
    quote_volume: Decimal
    close_time_ms: int


@dataclass(frozen=True, slots=True)
class LiquidityGateResult:
    eligible: Mapping[str, Ticker24h]
    below_minimum: frozenset[str]
    missing: frozenset[str]


def parse_and_filter_tickers(
    payload: Any,
    *,
    universe: Mapping[str, SymbolSpec],
    minimum_quote_volume: Decimal,
) -> LiquidityGateResult:
    if minimum_quote_volume < 0:
        raise ValueError("minimum quote volume must not be negative")
    if not isinstance(payload, list):
        raise ContractError("24h ticker response must be an array")
    eligible: dict[str, Ticker24h] = {}
    below_minimum: set[str] = set()
    seen: set[str] = set()
    mapped_universe_records = 0
    for raw in payload:
        if not isinstance(raw, dict):
            raise ContractError("24h ticker record must be an object")
        symbol = raw.get("symbol")
        if not isinstance(symbol, str):
            raise ContractError("24h ticker is missing symbol")
        if symbol not in universe:
            continue
        mapped_universe_records += 1
        if symbol in seen:
            raise ContractError("24h ticker contains duplicate universe symbol")
        seen.add(symbol)
        try:
            quote_volume = parse_decimal(raw.get("quoteVolume"), field_name="quoteVolume")
            close_time = parse_timestamp_ms(raw.get("closeTime"), field_name="closeTime")
        except DomainValidationError as exc:
            raise ContractError(f"invalid 24h ticker for {symbol}") from exc
        if quote_volume < 0:
            raise ContractError("24h ticker quoteVolume must not be negative")
        if quote_volume >= minimum_quote_volume:
            eligible[symbol] = Ticker24h(symbol, quote_volume, close_time)
        else:
            below_minimum.add(symbol)
    if mapped_universe_records == 0:
        raise ContractError("24h ticker did not map any universe symbols")
    return LiquidityGateResult(
        eligible=MappingProxyType(dict(eligible)),
        below_minimum=frozenset(below_minimum),
        missing=frozenset(universe).difference(seen),
    )
