from __future__ import annotations

import inspect
import unittest
from decimal import Decimal

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    HttpResponse,
    IpBanCircuit,
)
from top_futures_notification_bot.domain import ReasonCode
from top_futures_notification_bot.open_interest import (
    OpenInterestContractError,
    collect_open_interest_changes,
    fetch_open_interest_change,
    parse_open_interest_history,
)
from top_futures_notification_bot.weight import RequestWeightGovernor

from .test_binance_http import FakeTransport, MutableClock

AS_OF = 1_796_259_900_000
PRIOR = AS_OF - 300_000


def point(time: int, value: str, symbol: str = "BTCUSDT") -> dict[str, object]:
    return {"symbol": symbol, "sumOpenInterestValue": value, "timestamp": time}


class OpenInterestTests(unittest.TestCase):
    def parse(self, payload: object):  # type: ignore[no-untyped-def]
        return parse_open_interest_history(
            payload,
            symbol="BTCUSDT",
            as_of_ms=AS_OF,
            reference_time_ms=AS_OF,
            stale_tolerance_ms=90_000,
        )

    def test_d5_oi_01_reversed_order_and_signed_change(self) -> None:
        result = self.parse([point(AS_OF, "110"), point(PRIOR, "100")])
        self.assertEqual(result.change_percent, Decimal("10.0"))
        self.assertEqual((result.prior_time_ms, result.current_time_ms), (PRIOR, AS_OF))

    def test_reference_time_is_required_and_plausible_across_public_api(self) -> None:
        for callable_ in (
            parse_open_interest_history,
            fetch_open_interest_change,
            collect_open_interest_changes,
        ):
            parameter = inspect.signature(callable_).parameters["reference_time_ms"]
            self.assertIs(parameter.default, inspect.Parameter.empty)
        for invalid in (True, 0, "1796259900000"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_open_interest_history(
                    [point(PRIOR, "100"), point(AS_OF, "110")],
                    symbol="BTCUSDT",
                    as_of_ms=AS_OF,
                    reference_time_ms=invalid,  # type: ignore[arg-type]
                    stale_tolerance_ms=90_000,
                )

    def test_d5_oi_02_missing_duplicate_stale_zero_and_ambiguous(self) -> None:
        cases = (
            ([point(AS_OF, "100")], ReasonCode.MISSING_OI_PRIOR),
            ([point(PRIOR, "100")], ReasonCode.MISSING_OI_CURRENT),
            ([point(PRIOR, "100"), point(PRIOR, "101")], ReasonCode.DUPLICATE_OI_TIMESTAMP),
            ([point(PRIOR - 90_001, "100"), point(AS_OF, "101")], ReasonCode.STALE_OI),
            ([point(PRIOR, "0"), point(AS_OF, "1")], ReasonCode.INVALID_OI_PRIOR),
            (
                [point(PRIOR, "100"), point(AS_OF, "101"), point(AS_OF - 1, "102")],
                ReasonCode.MISALIGNED_OI,
            ),
        )
        for payload, reason in cases:
            with (
                self.subTest(reason=reason),
                self.assertRaises(OpenInterestContractError) as context,
            ):
                self.parse(payload)
            self.assertEqual(context.exception.reason, reason)

    def test_boundary_alignment_is_exact_and_tolerance_is_freshness_only(self) -> None:
        with self.assertRaises(OpenInterestContractError) as context:
            self.parse([point(PRIOR + 90_000, "100"), point(AS_OF - 90_000, "90")])
        self.assertEqual(context.exception.reason, ReasonCode.STALE_OI)
        with self.assertRaises(OpenInterestContractError) as context:
            self.parse([point(PRIOR, "100"), point(AS_OF + 1, "110")])
        self.assertEqual(context.exception.reason, ReasonCode.STALE_OI)
        exact = [point(PRIOR, "100"), point(AS_OF, "110")]
        parsed = parse_open_interest_history(
            exact,
            symbol="BTCUSDT",
            as_of_ms=AS_OF,
            reference_time_ms=AS_OF + 90_000,
            stale_tolerance_ms=90_000,
        )
        self.assertEqual(parsed.change_percent, Decimal("10.0"))
        for received_at in (AS_OF - 1, AS_OF + 90_001):
            with self.assertRaises(OpenInterestContractError) as context:
                parse_open_interest_history(
                    exact,
                    symbol="BTCUSDT",
                    as_of_ms=AS_OF,
                    reference_time_ms=received_at,
                    stale_tolerance_ms=90_000,
                )
            self.assertEqual(context.exception.reason, ReasonCode.STALE_OI)

    def test_sum_value_field_and_contract_shape(self) -> None:
        wrong_field = [
            {"symbol": "BTCUSDT", "sumOpenInterest": "100", "timestamp": PRIOR},
            point(AS_OF, "100"),
        ]
        with self.assertRaises(OpenInterestContractError):
            self.parse(wrong_field)
        with self.assertRaises(ValueError):
            parse_open_interest_history(
                [],
                symbol="BTCUSDT",
                as_of_ms=AS_OF,
                reference_time_ms=AS_OF,
                stale_tolerance_ms=90_001,
            )
        with self.assertRaises(OpenInterestContractError) as context:
            self.parse({})
        self.assertEqual(context.exception.reason, ReasonCode.MISALIGNED_OI)


class OpenInterestFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_params_and_contract_failure_result(self) -> None:
        clock = MutableClock()
        transport = FakeTransport(
            [HttpResponse(200, {}, [point(PRIOR, "100"), point(AS_OF, "110")])]
        )
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        result = await fetch_open_interest_change(
            client=client,
            symbol="BTCUSDT",
            as_of_ms=AS_OF,
            reference_time_ms=AS_OF + 90_000,
            stale_tolerance_ms=90_000,
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertTrue(result.is_success)
        self.assertEqual(
            transport.requests[0][1],
            {
                "symbol": "BTCUSDT",
                "period": "5m",
                "startTime": PRIOR,
                "endTime": AS_OF,
                "limit": 2,
            },
        )
        request_params = transport.requests[0][1]
        assert request_params is not None
        end_time = request_params["endTime"]
        assert isinstance(end_time, int)
        self.assertLessEqual(end_time, AS_OF)

        stale_transport = FakeTransport(
            [HttpResponse(200, {}, [point(PRIOR, "100"), point(AS_OF, "110")])]
        )
        stale_client = BinanceHttpClient(
            transport=stale_transport,
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        stale = await fetch_open_interest_change(
            client=stale_client,
            symbol="BTCUSDT",
            as_of_ms=AS_OF,
            reference_time_ms=AS_OF + 90_001,
            stale_tolerance_ms=90_000,
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertFalse(stale.is_success)
        self.assertEqual(stale.reason, ReasonCode.STALE_OI)

    async def test_collector_caps_enrichment_at_twenty(self) -> None:
        clock = MutableClock()
        payload = [point(PRIOR, "100", "A"), point(AS_OF, "110", "A")]
        transport = FakeTransport([HttpResponse(200, {}, payload)])
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        results = await collect_open_interest_changes(
            client=client,
            symbols=["A"],
            as_of_ms=AS_OF,
            reference_time_ms=AS_OF,
            stale_tolerance_ms=90_000,
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertTrue(results["A"].is_success)
        with self.assertRaises(ValueError):
            await collect_open_interest_changes(
                client=client,
                symbols=[f"S{i}" for i in range(21)],
                as_of_ms=AS_OF,
                reference_time_ms=AS_OF,
                stale_tolerance_ms=90_000,
                deadline=BatchDeadline.after(10, monotonic=clock),
            )
