"""Fail-closed Rapid REST verification using the approved book/premium contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from .binance_http import (
    BatchDeadline,
    BatchDeadlineExceeded,
    BinanceHttpClient,
    ContractError,
    IpBanned,
    RateLimited,
)
from .book import BookSnapshot, parse_and_gate_books
from .domain import ReasonCode
from .premium import PremiumSnapshot, parse_and_gate_premiums
from .rapid_detection import RapidPendingEvent


class RapidVerificationSource(Protocol):
    async def books(self) -> Any: ...
    async def premiums(self) -> Any: ...


class ProductionRapidVerificationSource:
    """Borrow the shared public client; ownership and shutdown remain with the host service."""

    def __init__(
        self,
        client: BinanceHttpClient,
        *,
        deadline_seconds: float = 8,
    ) -> None:
        if deadline_seconds <= 0:
            raise ValueError("Rapid verification deadline must be positive")
        self._client = client
        self._deadline_seconds = deadline_seconds

    async def books(self) -> Any:
        return await self._client.get_json(
            "/fapi/v1/ticker/bookTicker",
            documented_weight=5,
            params=None,
            deadline=BatchDeadline.after(self._deadline_seconds),
        )

    async def premiums(self) -> Any:
        return await self._client.get_json(
            "/fapi/v1/premiumIndex",
            documented_weight=10,
            params=None,
            deadline=BatchDeadline.after(self._deadline_seconds),
        )


@dataclass(frozen=True, slots=True)
class RapidMarketSnapshot:
    books_payload: Any
    books_received_ms: int
    premiums_payload: Any
    premiums_received_ms: int


class RapidSnapshotCache:
    """Single-flight all-symbol B05/B06 snapshot shared by all four workers."""

    def __init__(
        self,
        source: RapidVerificationSource,
        *,
        now_ms: Callable[[], int],
        ttl_ms: int = 1_000,
    ) -> None:
        if ttl_ms < 0:
            raise ValueError("Rapid snapshot TTL cannot be negative")
        self._source, self._now_ms, self._ttl_ms = source, now_ms, ttl_ms
        self._cached: RapidMarketSnapshot | None = None
        self._task: asyncio.Task[RapidMarketSnapshot] | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> RapidMarketSnapshot:
        now = self._now_ms()
        if self._cached is not None and now - self._cached.premiums_received_ms <= self._ttl_ms:
            return self._cached
        async with self._lock:
            if self._task is None:
                self._task = asyncio.create_task(self._fetch(), name="rapid-market-snapshot")
            task = self._task
        try:
            snapshot = await asyncio.shield(task)
            self._cached = snapshot
            return snapshot
        finally:
            async with self._lock:
                if self._task is task and task.done():
                    self._task = None

    async def _fetch(self) -> RapidMarketSnapshot:
        books = await self._source.books()
        books_received = self._now_ms()
        premiums = await self._source.premiums()
        premiums_received = self._now_ms()
        return RapidMarketSnapshot(books, books_received, premiums, premiums_received)


@dataclass(frozen=True, slots=True)
class RapidVerification:
    event: RapidPendingEvent
    book: BookSnapshot
    premium: PremiumSnapshot
    last_mark_deviation_percent: Decimal
    evaluated_time_ms: int


@dataclass(frozen=True, slots=True)
class RapidVerificationResult:
    value: RapidVerification | None
    reason: ReasonCode | None


class RapidRestVerifier:
    def __init__(
        self,
        *,
        source: RapidVerificationSource,
        universe: Callable[[], frozenset[str]],
        now_ms: Callable[[], int],
        maximum_age_ms: int = 15_000,
        deadline_seconds: float = 8,
        maximum_event_age_ms: int = 15_000,
        maximum_spread_bps: Decimal = Decimal("5"),
        minimum_top_book_notional: Decimal = Decimal("10000"),
        maximum_last_mark_deviation_percent: Decimal = Decimal("2"),
        current_generation: Callable[[], int] = lambda: 0,
    ) -> None:
        thresholds = (
            maximum_age_ms,
            deadline_seconds,
            maximum_event_age_ms,
            maximum_spread_bps,
            minimum_top_book_notional,
            maximum_last_mark_deviation_percent,
        )
        if any(value < 0 for value in thresholds) or deadline_seconds == 0:
            raise ValueError("Rapid verification policy must be non-negative with a deadline")
        self._snapshots = RapidSnapshotCache(source, now_ms=now_ms)
        self._universe, self._now_ms = universe, now_ms
        self._maximum_age_ms, self._deadline_seconds = maximum_age_ms, deadline_seconds
        self._maximum_event_age_ms = maximum_event_age_ms
        self._maximum_spread_bps = maximum_spread_bps
        self._minimum_top_book_notional = minimum_top_book_notional
        self._maximum_last_mark_deviation_percent = maximum_last_mark_deviation_percent
        self._current_generation = current_generation

    async def verify(
        self, event: RapidPendingEvent, *, generation: int = 0
    ) -> RapidVerificationResult:
        if not self._checkpoint(event, generation):
            return RapidVerificationResult(None, ReasonCode.RAPID_SYMBOL_OUT_OF_SCOPE)
        try:
            async with asyncio.timeout(self._deadline_seconds):
                snapshot = await self._snapshots.get()
                if not self._checkpoint(event, generation):
                    return RapidVerificationResult(None, ReasonCode.RAPID_SYMBOL_OUT_OF_SCOPE)
                books = parse_and_gate_books(
                    snapshot.books_payload,
                    universe=(event.symbol,),
                    reference_time_ms=snapshot.books_received_ms,
                    maximum_age_ms=self._maximum_age_ms,
                    maximum_spread_bps=self._maximum_spread_bps,
                    minimum_top_book_notional=self._minimum_top_book_notional,
                )
                if event.symbol not in books.eligible:
                    return RapidVerificationResult(
                        None, _book_reason(books.rejected[event.symbol])
                    )
                premiums = parse_and_gate_premiums(
                    snapshot.premiums_payload,
                    symbols=(event.symbol,),
                    reference_time_ms=snapshot.premiums_received_ms,
                    maximum_age_ms=self._maximum_age_ms,
                )
                if event.symbol not in premiums.eligible:
                    return RapidVerificationResult(
                        None, _premium_reason(premiums.rejected[event.symbol])
                    )
                book, premium = books.eligible[event.symbol], premiums.eligible[event.symbol]
                if not self._checkpoint(event, generation):
                    return RapidVerificationResult(None, ReasonCode.RAPID_SYMBOL_OUT_OF_SCOPE)
                deviation = (
                    abs(event.current.price - premium.mark_price)
                    / premium.mark_price
                    * Decimal("100")
                )
                if deviation > self._maximum_last_mark_deviation_percent:
                    return RapidVerificationResult(
                        None, ReasonCode.RAPID_LAST_MARK_DIVERGENCE
                    )
                return RapidVerificationResult(
                    RapidVerification(event, book, premium, deviation, self._now_ms()), None
                )
        except TimeoutError:
            return RapidVerificationResult(None, ReasonCode.RAPID_VERIFY_TIMEOUT)
        except IpBanned:
            return RapidVerificationResult(None, ReasonCode.RAPID_BANNED_418)
        except RateLimited:
            return RapidVerificationResult(None, ReasonCode.RAPID_RATE_LIMITED)
        except (ContractError, BatchDeadlineExceeded, KeyError, ValueError):
            return RapidVerificationResult(None, ReasonCode.RAPID_SCHEMA_MISMATCH)
        except Exception:
            return RapidVerificationResult(None, ReasonCode.RAPID_SCHEMA_MISMATCH)

    def _checkpoint(self, event: RapidPendingEvent, generation: int) -> bool:
        age = self._now_ms() - event.current.event_time_ms
        return (
            event.symbol in self._universe()
            and self._current_generation() == generation
            and 0 <= age <= self._maximum_event_age_ms
        )


def _book_reason(reason: ReasonCode) -> ReasonCode:
    return {
        ReasonCode.STALE_BOOK: ReasonCode.RAPID_STALE_BOOK,
        ReasonCode.SPREAD_TOO_WIDE: ReasonCode.RAPID_SPREAD_TOO_WIDE,
        ReasonCode.LOW_TOP_BOOK_NOTIONAL: ReasonCode.RAPID_LOW_TOP_BOOK_NOTIONAL,
    }.get(reason, ReasonCode.RAPID_SCHEMA_MISMATCH)


def _premium_reason(reason: ReasonCode) -> ReasonCode:
    return {
        ReasonCode.STALE_PREMIUM: ReasonCode.RAPID_STALE_MARK,
    }.get(reason, ReasonCode.RAPID_SCHEMA_MISMATCH)
