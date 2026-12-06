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
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.premium import (
    fetch_and_gate_premiums,
    parse_and_gate_premiums,
    parse_funding_intervals,
)
from top_futures_notification_bot.weight import RequestWeightGovernor

from .helpers import load_json
from .test_binance_http import FakeTransport, MutableClock

NOW = 1_796_259_900_000


def premium(
    symbol: str, *, mark: str = "101", index: str = "100", funding: str = "0.0001", time: int = NOW
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "markPrice": mark,
        "indexPrice": index,
        "lastFundingRate": funding,
        "time": time,
    }


class PremiumTests(unittest.TestCase):
    def test_d5_prm_01_missing_stale_and_invalid(self) -> None:
        payload = [
            premium("GOOD"),
            premium("STALE", time=NOW - 15_001),
            premium("MARKZERO", mark="0"),
            premium("INDEXZERO", index="0"),
            {"symbol": "BADFUND", "markPrice": "1", "indexPrice": "1", "time": NOW},
            {"unidentifiable": True},
        ]
        result = parse_and_gate_premiums(
            payload,
            symbols={"GOOD", "STALE", "MARKZERO", "INDEXZERO", "BADFUND", "MISSING"},
            reference_time_ms=NOW,
            maximum_age_ms=15_000,
        )
        good = result.eligible["GOOD"]
        self.assertEqual(good.funding_rate_percent, Decimal("0.0100"))
        self.assertEqual(good.basis_percent, Decimal("1.00"))
        self.assertEqual(good.funding_interval_hours, 8)
        self.assertEqual(result.rejected["STALE"], ReasonCode.STALE_PREMIUM)
        self.assertEqual(result.rejected["MISSING"], ReasonCode.MISSING_PREMIUM)
        for symbol in ("MARKZERO", "INDEXZERO", "BADFUND"):
            self.assertEqual(result.rejected[symbol], ReasonCode.INVALID_MARK_OR_INDEX)
        with self.assertRaises(ContractError):
            parse_and_gate_premiums(
                [premium("GOOD"), premium("GOOD")],
                symbols={"GOOD"},
                reference_time_ms=NOW,
                maximum_age_ms=15_000,
            )

    def test_premium_boundary_and_contract(self) -> None:
        result = parse_and_gate_premiums(
            [premium("X", time=NOW - 15_000)],
            symbols={"X"},
            reference_time_ms=NOW,
            maximum_age_ms=15_000,
        )
        self.assertIn("X", result.eligible)
        with self.assertRaises(ContractError):
            parse_and_gate_premiums({}, symbols=set(), reference_time_ms=NOW, maximum_age_ms=0)
        with self.assertRaises(ValueError):
            parse_and_gate_premiums([], symbols=set(), reference_time_ms=NOW, maximum_age_ms=-1)

    def test_funding_interval_override_and_contract(self) -> None:
        intervals = parse_funding_intervals(load_json("binance/funding_info/success.json"))
        result = parse_and_gate_premiums(
            [premium("SOLUSDT")],
            symbols={"SOLUSDT"},
            reference_time_ms=NOW,
            maximum_age_ms=15_000,
            funding_intervals=intervals,
        )
        self.assertEqual(result.eligible["SOLUSDT"].funding_interval_hours, 4)
        with self.assertRaises(ContractError):
            parse_funding_intervals([{"symbol": "BTCUSDT", "fundingIntervalHours": 0}])


class PremiumFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_symbol_premium_has_no_symbol_param(self) -> None:
        clock = MutableClock()
        transport = FakeTransport([HttpResponse(200, {}, [premium("BTCUSDT")])])
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        result = await fetch_and_gate_premiums(
            client=client,
            symbols={"BTCUSDT"},
            reference_time_ms=NOW,
            maximum_age_ms=15_000,
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertIn("BTCUSDT", result.eligible)
        self.assertEqual(transport.requests, [("/fapi/v1/premiumIndex", None)])
