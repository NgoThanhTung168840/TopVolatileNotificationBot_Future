"""All-symbol best-book parsing, freshness checks and execution gates."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from .binance_http import BatchDeadline, BinanceHttpClient, ContractError
from .domain import DomainValidationError, ReasonCode, parse_decimal, parse_timestamp_ms

TEN_THOUSAND = Decimal("10000")


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    symbol: str
    bid_price: Decimal
    bid_qty: Decimal
    ask_price: Decimal
    ask_qty: Decimal
    exchange_time_ms: int
    spread_bps: Decimal
    top_book_notional: Decimal


@dataclass(frozen=True, slots=True)
class BookGateResult:
    eligible: Mapping[str, BookSnapshot]
    rejected: Mapping[str, ReasonCode]
    missing: frozenset[str]


def parse_and_gate_books(
    payload: Any,
    *,
    universe: Iterable[str],
    reference_time_ms: int,
    maximum_age_ms: int,
    maximum_spread_bps: Decimal,
    minimum_top_book_notional: Decimal,
) -> BookGateResult:
    if maximum_age_ms < 0 or maximum_spread_bps < 0 or minimum_top_book_notional < 0:
        raise ValueError("book gate thresholds must be non-negative")
    if not isinstance(payload, list):
        raise ContractError("bookTicker response must be an array")
    wanted = frozenset(universe)
    seen: set[str] = set()
    eligible: dict[str, BookSnapshot] = {}
    rejected: dict[str, ReasonCode] = {}
    for raw in payload:
        if not isinstance(raw, dict) or not isinstance(raw.get("symbol"), str):
            raise ContractError("bookTicker record must contain symbol")
        symbol = raw["symbol"]
        if symbol not in wanted:
            continue
        if symbol in seen:
            raise ContractError("bookTicker contains duplicate universe symbol")
        seen.add(symbol)
        try:
            bid = parse_decimal(raw.get("bidPrice"), field_name="bidPrice")
            bid_qty = parse_decimal(raw.get("bidQty"), field_name="bidQty")
            ask = parse_decimal(raw.get("askPrice"), field_name="askPrice")
            ask_qty = parse_decimal(raw.get("askQty"), field_name="askQty")
            exchange_time = parse_timestamp_ms(raw.get("time"), field_name="book.time")
        except DomainValidationError:
            rejected[symbol] = ReasonCode.INVALID_BOOK
            continue
        if bid <= 0 or ask <= 0 or bid_qty <= 0 or ask_qty <= 0 or ask < bid:
            rejected[symbol] = ReasonCode.INVALID_BOOK
            continue
        age = reference_time_ms - exchange_time
        if age < 0 or age > maximum_age_ms:
            rejected[symbol] = ReasonCode.STALE_BOOK
            continue
        spread = (ask - bid) / ((ask + bid) / 2) * TEN_THOUSAND
        top_notional = min(bid * bid_qty, ask * ask_qty)
        if spread > maximum_spread_bps:
            rejected[symbol] = ReasonCode.SPREAD_TOO_WIDE
            continue
        if top_notional < minimum_top_book_notional:
            rejected[symbol] = ReasonCode.LOW_TOP_BOOK_NOTIONAL
            continue
        eligible[symbol] = BookSnapshot(
            symbol, bid, bid_qty, ask, ask_qty, exchange_time, spread, top_notional
        )
    missing = wanted.difference(seen)
    for symbol in missing:
        rejected[symbol] = ReasonCode.MISSING_BOOK
    return BookGateResult(
        eligible=MappingProxyType(eligible),
        rejected=MappingProxyType(rejected),
        missing=missing,
    )


async def fetch_and_gate_books(
    *,
    client: BinanceHttpClient,
    universe: Iterable[str],
    reference_time_ms: int,
    maximum_age_ms: int,
    maximum_spread_bps: Decimal,
    minimum_top_book_notional: Decimal,
    deadline: BatchDeadline,
) -> BookGateResult:
    """Fetch the all-symbol book once, without a symbol query, then apply local gates."""

    payload = await client.get_json(
        "/fapi/v1/ticker/bookTicker", documented_weight=5, params=None, deadline=deadline
    )
    return parse_and_gate_books(
        payload,
        universe=universe,
        reference_time_ms=reference_time_ms,
        maximum_age_ms=maximum_age_ms,
        maximum_spread_bps=maximum_spread_bps,
        minimum_top_book_notional=minimum_top_book_notional,
    )
