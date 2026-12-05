"""Exchange-info contract, universe filter and TTL cache."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .binance_http import ContractError

_SYMBOL = re.compile(r"^[A-Z0-9_]{2,40}$")


@dataclass(frozen=True, slots=True)
class SymbolSpec:
    symbol: str
    quote_asset: str
    contract_type: str
    status: str


@dataclass(frozen=True, slots=True)
class ExchangeSnapshot:
    symbols: Mapping[str, SymbolSpec]
    request_weight_limit: int


def parse_exchange_info(payload: Any) -> ExchangeSnapshot:
    if not isinstance(payload, dict):
        raise ContractError("exchangeInfo must be an object")
    symbols_raw = payload.get("symbols")
    limits_raw = payload.get("rateLimits")
    if not isinstance(symbols_raw, list) or not isinstance(limits_raw, list):
        raise ContractError("exchangeInfo is missing symbols or rateLimits")

    matched_limits: list[int] = []
    for raw in limits_raw:
        if not isinstance(raw, dict):
            continue
        if (
            raw.get("rateLimitType") == "REQUEST_WEIGHT"
            and raw.get("interval") == "MINUTE"
            and raw.get("intervalNum") == 1
        ):
            limit = raw.get("limit")
            if isinstance(limit, int) and limit > 0:
                matched_limits.append(limit)
    if not matched_limits:
        raise ContractError("exchangeInfo lacks a minute REQUEST_WEIGHT limit")
    if len(matched_limits) != 1:
        raise ContractError("exchangeInfo contains duplicate minute REQUEST_WEIGHT limits")
    request_weight_limit = matched_limits[0]

    universe: dict[str, SymbolSpec] = {}
    for raw in symbols_raw:
        if not isinstance(raw, dict):
            raise ContractError("exchangeInfo symbol must be an object")
        required = ("symbol", "quoteAsset", "contractType", "status")
        if any(not isinstance(raw.get(key), str) for key in required):
            raise ContractError("exchangeInfo symbol is missing required fields")
        spec = SymbolSpec(
            symbol=raw["symbol"],
            quote_asset=raw["quoteAsset"],
            contract_type=raw["contractType"],
            status=raw["status"],
        )
        if _SYMBOL.fullmatch(spec.symbol) is None:
            # Binance can publish Unicode or otherwise unsupported contract names.
            # They are outside this bot's explicit ASCII symbol scope and must not
            # make the entire eligible USD-M universe unavailable.
            continue
        if (
            spec.quote_asset == "USDT"
            and spec.contract_type == "PERPETUAL"
            and spec.status == "TRADING"
        ):
            if spec.symbol in universe:
                raise ContractError("exchangeInfo contains duplicate symbols")
            universe[spec.symbol] = spec
    if not universe:
        raise ContractError("exchangeInfo produced an empty eligible universe")
    return ExchangeSnapshot(
        symbols=MappingProxyType(dict(universe)), request_weight_limit=request_weight_limit
    )


Loader = Callable[[], Awaitable[ExchangeSnapshot]]


class ExchangeInfoCache:
    """Single-flight in-memory TTL cache; expired failures never serve stale data."""

    def __init__(self, *, ttl_seconds: float, monotonic: Callable[[], float]) -> None:
        if ttl_seconds <= 0:
            raise ValueError("exchange-info TTL must be positive")
        self._ttl = ttl_seconds
        self._monotonic = monotonic
        self._value: ExchangeSnapshot | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self, loader: Loader) -> ExchangeSnapshot:
        now = self._monotonic()
        if self._value is not None and now < self._expires_at:
            return self._value
        async with self._lock:
            now = self._monotonic()
            if self._value is not None and now < self._expires_at:
                return self._value
            value = await loader()
            self._value = value
            self._expires_at = self._monotonic() + self._ttl
            return value
