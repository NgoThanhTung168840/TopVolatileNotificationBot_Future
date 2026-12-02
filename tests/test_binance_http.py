from __future__ import annotations

import unittest
from collections.abc import Mapping
from decimal import Decimal

from top_futures_notification_bot.binance_http import (
    BinanceHttpClient,
    ContractError,
    HttpResponse,
    HttpxTransport,
    IpBanned,
    RateLimited,
    RequestRejected,
    TransportFailure,
)
from top_futures_notification_bot.weight import RequestWeightGovernor


class MutableClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeTransport:
    def __init__(self, outcomes: list[HttpResponse | Exception]) -> None:
        self.outcomes = outcomes
        self.calls = 0
        self.closed = False

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        del path, params
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed = True


class HttpClientTests(unittest.IsolatedAsyncioTestCase):
    def make_client(
        self,
        outcomes: list[HttpResponse | Exception],
        *,
        retries: int = 2,
    ) -> tuple[BinanceHttpClient, FakeTransport, list[float]]:
        clock = MutableClock()
        governor = RequestWeightGovernor(limit=2400, headroom=Decimal("0.25"), monotonic=clock)
        transport = FakeTransport(outcomes)
        sleeps: list[float] = []

        async def sleep(delay: float) -> None:
            sleeps.append(delay)
            clock.now += delay

        client = BinanceHttpClient(
            transport=transport,
            governor=governor,
            max_retries=retries,
            sleep=sleep,
            jitter=lambda: 0.1,
        )
        return client, transport, sleeps

    async def test_d2_http_01_success_and_malformed_json(self) -> None:
        client, _, _ = self.make_client(
            [HttpResponse(200, {"X-MBX-USED-WEIGHT-1M": "1"}, {"serverTime": 1})]
        )
        self.assertEqual(
            await client.get_json("/fapi/v1/time", documented_weight=1),
            {"serverTime": 1},
        )

        malformed, _, _ = self.make_client(
            [HttpResponse(200, {}, json_error=ValueError("bad json"))]
        )
        with self.assertRaises(ContractError):
            await malformed.get_json("/fapi/v1/time", documented_weight=1)

    async def test_d2_http_02_transport_and_5xx_retries(self) -> None:
        client, transport, sleeps = self.make_client(
            [
                TransportFailure("reset"),
                HttpResponse(500, {}),
                HttpResponse(200, {}, {"ok": True}),
            ]
        )
        result = await client.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(transport.calls, 3)
        self.assertEqual(sleeps, [0.6, 1.1])

    async def test_d2_http_03_429_honors_retry_after(self) -> None:
        client, transport, sleeps = self.make_client(
            [HttpResponse(429, {"Retry-After": "2"}), HttpResponse(200, {}, {"ok": True})]
        )
        self.assertEqual(await client.get_json("/fapi/v1/time", documented_weight=1), {"ok": True})
        self.assertEqual(transport.calls, 2)
        self.assertEqual(sleeps, [2.0])

        limited, _, _ = self.make_client([HttpResponse(429, {"Retry-After": "3"})], retries=0)
        with self.assertRaises(RateLimited) as context:
            await limited.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(context.exception.retry_after, 3.0)

    async def test_d2_http_04_418_never_retries(self) -> None:
        client, transport, sleeps = self.make_client(
            [HttpResponse(418, {"Retry-After": "60"}), HttpResponse(200, {}, {})]
        )
        with self.assertRaises(IpBanned):
            await client.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(transport.calls, 1)
        self.assertEqual(sleeps, [])

    async def test_non_retryable_4xx_and_endpoint_allowlist(self) -> None:
        client, transport, _ = self.make_client([HttpResponse(400, {})])
        with self.assertRaises(RequestRejected):
            await client.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(transport.calls, 1)
        with self.assertRaises(ValueError):
            await client.get_json("/fapi/v1/not-approved", documented_weight=1)

    async def test_terminal_transport_408_5xx_close_and_invalid_retry(self) -> None:
        cases: tuple[tuple[list[HttpResponse | Exception], type[Exception]], ...] = (
            ([TransportFailure("reset")], TransportFailure),
            ([HttpResponse(408, {})], RequestRejected),
            ([HttpResponse(503, {})], RequestRejected),
        )
        for outcomes, expected in cases:
            client, transport, _ = self.make_client(outcomes, retries=0)
            with self.subTest(expected=expected), self.assertRaises(expected):
                await client.get_json("/fapi/v1/time", documented_weight=1)
            await client.aclose()
            self.assertTrue(transport.closed)
        with self.assertRaises(ValueError):
            BinanceHttpClient(
                transport=FakeTransport([]),
                governor=RequestWeightGovernor(
                    limit=10, headroom=Decimal("0.2"), monotonic=MutableClock()
                ),
                max_retries=-1,
            )

    async def test_retry_after_invalid_header_and_case_insensitive_weight(self) -> None:
        client, _, sleeps = self.make_client(
            [HttpResponse(429, {"retry-after": "bad"}), HttpResponse(200, {}, {})]
        )
        self.assertEqual(await client.get_json("/fapi/v1/time", documented_weight=1), {})
        self.assertEqual(sleeps, [])
        banned, _, _ = self.make_client([HttpResponse(418, {"Retry-After": "-1"})])
        with self.assertRaises(IpBanned) as context:
            await banned.get_json("/fapi/v1/time", documented_weight=1)
        self.assertIsNone(context.exception.retry_after)

    def test_httpx_transport_rejects_invalid_limits(self) -> None:
        for timeout, concurrency in ((0, 1), (1, 0)):
            with (
                self.subTest(timeout=timeout, concurrency=concurrency),
                self.assertRaises(ValueError),
            ):
                HttpxTransport(
                    base_url="https://fapi.binance.com",
                    timeout_seconds=timeout,
                    concurrency=concurrency,
                )
