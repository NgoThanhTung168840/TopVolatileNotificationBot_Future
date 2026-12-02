from __future__ import annotations

import unittest
from decimal import Decimal

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    ContractError,
    HttpResponse,
    IpBanCircuit,
)
from top_futures_notification_bot.book import fetch_and_gate_books, parse_and_gate_books
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.weight import RequestWeightGovernor

from .test_binance_http import FakeTransport, MutableClock

AS_OF = 1_796_259_900_000


def book(
    symbol: str,
    *,
    bid: str = "99.975",
    ask: str = "100.025",
    bid_qty: str = "10",
    ask_qty: str = "20",
    time: int = AS_OF,
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "bidPrice": bid,
        "bidQty": bid_qty,
        "askPrice": ask,
        "askQty": ask_qty,
        "time": time,
    }


class BookTests(unittest.TestCase):
    def gate(self, payload: object, universe: set[str] | None = None):  # type: ignore[no-untyped-def]
        return parse_and_gate_books(
            payload,
            universe=universe or {"BTCUSDT"},
            reference_time_ms=AS_OF,
            maximum_age_ms=15_000,
            maximum_spread_bps=Decimal("5"),
            minimum_top_book_notional=Decimal("0"),
        )

    def test_d4_book_01_invalid_stale_missing_and_duplicate(self) -> None:
        cases = (
            (book("BTCUSDT", bid="0"), ReasonCode.INVALID_BOOK),
            (book("BTCUSDT", bid="101", ask="100"), ReasonCode.INVALID_BOOK),
            (book("BTCUSDT", bid_qty="0"), ReasonCode.INVALID_BOOK),
            (book("BTCUSDT", time=AS_OF - 15_001), ReasonCode.STALE_BOOK),
            (book("BTCUSDT", time=AS_OF + 1), ReasonCode.STALE_BOOK),
        )
        for record, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(self.gate([record]).rejected["BTCUSDT"], reason)
        self.assertEqual(self.gate([], {"BTCUSDT"}).rejected["BTCUSDT"], ReasonCode.MISSING_BOOK)
        with self.assertRaises(ContractError):
            self.gate([book("BTCUSDT"), book("BTCUSDT")])

    def test_d4_book_02_spread_boundaries(self) -> None:
        for spread, expected in (("4.99", True), ("5", True), ("5.01", False)):
            half = Decimal(spread) / Decimal("200")
            record = book("BTCUSDT", bid=str(Decimal("100") - half), ask=str(Decimal("100") + half))
            result = self.gate([record])
            self.assertEqual("BTCUSDT" in result.eligible, expected)
            if not expected:
                self.assertEqual(result.rejected["BTCUSDT"], ReasonCode.SPREAD_TOO_WIDE)

    def test_d4_book_03_top_notional_and_gate(self) -> None:
        result = self.gate([book("BTCUSDT", bid="99", ask="101", bid_qty="2", ask_qty="3")])
        self.assertEqual(result.rejected["BTCUSDT"], ReasonCode.SPREAD_TOO_WIDE)
        passed = parse_and_gate_books(
            [book("BTCUSDT", bid="100", ask="100", bid_qty="2", ask_qty="3")],
            universe={"BTCUSDT"},
            reference_time_ms=AS_OF,
            maximum_age_ms=0,
            maximum_spread_bps=Decimal("5"),
            minimum_top_book_notional=Decimal("200"),
        )
        self.assertEqual(passed.eligible["BTCUSDT"].top_book_notional, Decimal("200"))
        rejected = parse_and_gate_books(
            [book("BTCUSDT", bid="100", ask="100", bid_qty="2", ask_qty="3")],
            universe={"BTCUSDT"},
            reference_time_ms=AS_OF,
            maximum_age_ms=0,
            maximum_spread_bps=Decimal("5"),
            minimum_top_book_notional=Decimal("200.01"),
        )
        self.assertEqual(rejected.rejected["BTCUSDT"], ReasonCode.LOW_TOP_BOOK_NOTIONAL)

    def test_book_contract_and_threshold_adversarial(self) -> None:
        with self.assertRaises(ContractError):
            self.gate({})
        quarantined = self.gate([1, {"symbol": 1}, {"symbol": "UNRELATED", "bidPrice": None}])
        self.assertEqual(quarantined.rejected["BTCUSDT"], ReasonCode.MISSING_BOOK)
        requested_malformed = self.gate([{"symbol": "BTCUSDT"}])
        self.assertEqual(requested_malformed.rejected["BTCUSDT"], ReasonCode.INVALID_BOOK)
        with self.assertRaises(ValueError):
            parse_and_gate_books(
                [],
                universe=set(),
                reference_time_ms=AS_OF,
                maximum_age_ms=-1,
                maximum_spread_bps=Decimal("5"),
                minimum_top_book_notional=Decimal("0"),
            )


class BookFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_symbol_fetch_has_no_symbol_query(self) -> None:
        clock = MutableClock()
        transport = FakeTransport([HttpResponse(200, {}, [book("BTCUSDT")])])
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        result = await fetch_and_gate_books(
            client=client,
            universe={"BTCUSDT"},
            reference_time_ms=AS_OF,
            maximum_age_ms=15_000,
            maximum_spread_bps=Decimal("5"),
            minimum_top_book_notional=Decimal("0"),
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertIn("BTCUSDT", result.eligible)
        self.assertEqual(transport.requests, [("/fapi/v1/ticker/bookTicker", None)])
