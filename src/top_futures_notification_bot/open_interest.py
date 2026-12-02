"""Two-boundary OI history contract using sumOpenInterestValue."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .binance_http import (
    BatchDeadline,
    BatchDeadlineExceeded,
    BinanceHttpClient,
    IpBanned,
    RateLimited,
)
from .domain import DomainValidationError, ReasonCode, Result, parse_decimal, parse_timestamp_ms
from .weight import WeightBudgetExceeded

FIVE_MINUTES_MS = 300_000
HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class OpenInterestChange:
    symbol: str
    prior_value: Decimal
    current_value: Decimal
    prior_time_ms: int
    current_time_ms: int
    change_percent: Decimal


class OpenInterestContractError(ValueError):
    def __init__(self, reason: ReasonCode, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def parse_open_interest_history(
    payload: Any,
    *,
    symbol: str,
    as_of_ms: int,
    reference_time_ms: int,
    stale_tolerance_ms: int,
) -> OpenInterestChange:
    if not 0 <= stale_tolerance_ms <= 90_000:
        raise ValueError("OI stale tolerance must be in [0, 90000]ms")
    try:
        boundary_time = parse_timestamp_ms(as_of_ms, field_name="oi.asOf")
        received_at = parse_timestamp_ms(reference_time_ms, field_name="oi.referenceTime")
    except DomainValidationError as exc:
        raise ValueError(str(exc)) from exc
    if not 0 <= received_at - boundary_time <= stale_tolerance_ms:
        raise OpenInterestContractError(ReasonCode.STALE_OI, "OI snapshot exceeded freshness delay")
    if not isinstance(payload, list):
        raise OpenInterestContractError(
            ReasonCode.MISALIGNED_OI, "openInterestHist response must be an array"
        )
    records: list[tuple[int, Decimal]] = []
    for raw in payload:
        if not isinstance(raw, dict) or raw.get("symbol") != symbol:
            continue
        try:
            timestamp = parse_timestamp_ms(raw.get("timestamp"), field_name="oi.timestamp")
            value = parse_decimal(
                raw.get("sumOpenInterestValue"), field_name="sumOpenInterestValue"
            )
        except DomainValidationError as exc:
            raise OpenInterestContractError(ReasonCode.MISALIGNED_OI, str(exc)) from exc
        records.append((timestamp, value))
    if len({timestamp for timestamp, _ in records}) != len(records):
        raise OpenInterestContractError(ReasonCode.DUPLICATE_OI_TIMESTAMP, "duplicate OI timestamp")
    if len(records) > 2:
        raise OpenInterestContractError(
            ReasonCode.MISALIGNED_OI, "OI response contains records outside the two boundaries"
        )
    prior_target = boundary_time - FIVE_MINUTES_MS
    prior = _exact_match(records, prior_target)
    current = _exact_match(records, boundary_time)
    if prior is None:
        reason = ReasonCode.MISSING_OI_PRIOR if len(records) < 2 else ReasonCode.STALE_OI
        raise OpenInterestContractError(reason, "missing or stale prior OI boundary")
    if current is None:
        reason = ReasonCode.MISSING_OI_CURRENT if len(records) < 2 else ReasonCode.STALE_OI
        raise OpenInterestContractError(reason, "missing or stale current OI boundary")
    if prior[1] <= 0:
        raise OpenInterestContractError(ReasonCode.INVALID_OI_PRIOR, "prior OI must be positive")
    if current[1] < 0:
        raise OpenInterestContractError(ReasonCode.MISALIGNED_OI, "current OI must be non-negative")
    return OpenInterestChange(
        symbol,
        prior[1],
        current[1],
        prior[0],
        current[0],
        (current[1] - prior[1]) / prior[1] * HUNDRED,
    )


def _exact_match(records: list[tuple[int, Decimal]], target: int) -> tuple[int, Decimal] | None:
    matches = [record for record in records if record[0] == target]
    if len(matches) > 1:
        raise OpenInterestContractError(ReasonCode.MISALIGNED_OI, "ambiguous OI boundary")
    return matches[0] if matches else None


async def fetch_open_interest_change(
    *,
    client: BinanceHttpClient,
    symbol: str,
    as_of_ms: int,
    reference_time_ms: int,
    stale_tolerance_ms: int,
    deadline: BatchDeadline,
) -> Result[OpenInterestChange]:
    try:
        payload = await client.get_json(
            "/futures/data/openInterestHist",
            documented_weight=0,
            params={
                "symbol": symbol,
                "period": "5m",
                "startTime": as_of_ms - FIVE_MINUTES_MS,
                "endTime": as_of_ms,
                "limit": 2,
            },
            deadline=deadline,
        )
        return Result.success(
            parse_open_interest_history(
                payload,
                symbol=symbol,
                as_of_ms=as_of_ms,
                reference_time_ms=reference_time_ms,
                stale_tolerance_ms=stale_tolerance_ms,
            )
        )
    except OpenInterestContractError as exc:
        return Result.failure(exc.reason, str(exc))


async def collect_open_interest_changes(
    *,
    client: BinanceHttpClient,
    symbols: Iterable[str],
    as_of_ms: int,
    reference_time_ms: int,
    stale_tolerance_ms: int,
    deadline: BatchDeadline,
    concurrency: int = 8,
) -> Mapping[str, Result[OpenInterestChange]]:
    ordered = tuple(symbols)
    if len(ordered) > 20:
        raise ValueError("OI enrichment is limited to 20 symbols")
    if concurrency <= 0:
        raise ValueError("OI concurrency must be positive")
    semaphore = asyncio.Semaphore(concurrency)

    async def one(symbol: str) -> tuple[str, Result[OpenInterestChange]]:
        async with semaphore:
            try:
                result = await fetch_open_interest_change(
                    client=client,
                    symbol=symbol,
                    as_of_ms=as_of_ms,
                    reference_time_ms=reference_time_ms,
                    stale_tolerance_ms=stale_tolerance_ms,
                    deadline=deadline,
                )
            except (BatchDeadlineExceeded, IpBanned, RateLimited, WeightBudgetExceeded):
                raise
            except Exception as exc:
                result = Result.failure(ReasonCode.MISSING_OI_CURRENT, type(exc).__name__)
            return symbol, result

    pairs = await asyncio.gather(*(one(symbol) for symbol in ordered))
    return dict(pairs)
