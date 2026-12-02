from __future__ import annotations

import asyncio
import time
import unittest
from collections.abc import Mapping
from decimal import Decimal
from unittest.mock import patch

from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BatchDeadlineExceeded,
    BinanceHttpClient,
    ContractError,
    HttpResponse,
    HttpxTransport,
    IpBanCircuit,
    IpBanned,
    RateLimited,
    RequestRejected,
    TransportFailure,
)
from top_futures_notification_bot.weight import RequestWeightGovernor, WeightSnapshot


class MutableClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeTransport:
    def __init__(
        self, outcomes: list[HttpResponse | Exception], *, request_timeout_seconds: float = 5.0
    ) -> None:
        self.outcomes = outcomes
        self.calls = 0
        self.closed = False
        self.requests: list[tuple[str, Mapping[str, str | int] | None]] = []
        self.request_timeout_seconds = request_timeout_seconds

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        self.requests.append((path, params))
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed = True


class ControlledTransport:
    def __init__(self, *, request_timeout_seconds: float = 5.0) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self.request_timeout_seconds = request_timeout_seconds

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        del path, params
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return HttpResponse(200, {}, {"stale": True})

    async def aclose(self) -> None:
        return None


class GateResponseTransport:
    def __init__(self, response: HttpResponse, gate: asyncio.Event) -> None:
        self.response = response
        self.gate = gate
        self.started = asyncio.Event()
        self.request_timeout_seconds = 5.0

    async def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> HttpResponse:
        del path, params
        self.started.set()
        await self.gate.wait()
        return self.response

    async def aclose(self) -> None:
        return None


class BlockingGovernor(RequestWeightGovernor):
    def __init__(self, *, clock: MutableClock) -> None:
        super().__init__(limit=100, headroom=Decimal("0.2"), monotonic=clock, epoch_seconds=clock)
        self.reserve_started = asyncio.Event()
        self.release_reserve = asyncio.Event()

    async def reserve(self, weight: int) -> WeightSnapshot:
        self.reserve_started.set()
        await self.release_reserve.wait()
        return await super().reserve(weight)


class HttpClientTests(unittest.IsolatedAsyncioTestCase):
    def make_client(
        self,
        outcomes: list[HttpResponse | Exception],
        *,
        retries: int = 2,
    ) -> tuple[BinanceHttpClient, FakeTransport, list[float]]:
        clock = MutableClock()
        governor = RequestWeightGovernor(
            limit=2400,
            headroom=Decimal("0.25"),
            monotonic=clock,
            epoch_seconds=clock,
        )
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
            circuit=IpBanCircuit(monotonic=clock),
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

    async def test_targeted_params_are_forwarded_without_path_query(self) -> None:
        client, transport, _ = self.make_client([HttpResponse(200, {}, {})])
        params: dict[str, str | int] = {"symbol": "BTCUSDT", "interval": "1m", "limit": 6}
        await client.get_json("/fapi/v1/klines", documented_weight=1, params=params)
        self.assertEqual(transport.requests, [("/fapi/v1/klines", params)])
        with self.assertRaises(ValueError):
            await client.get_json("fapi/v1/time", documented_weight=1)
        with self.assertRaises(ValueError):
            await client.get_json("/fapi/v1/time?x=1", documented_weight=1)
        all_symbols, all_transport, _ = self.make_client([HttpResponse(200, {}, [])])
        await all_symbols.get_json("/fapi/v1/ticker/24hr", documented_weight=40)
        self.assertEqual(all_transport.requests, [("/fapi/v1/ticker/24hr", None)])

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

        fallback, _, fallback_sleeps = self.make_client(
            [HttpResponse(429, {}), HttpResponse(200, {}, {})]
        )
        await fallback.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(fallback_sleeps, [1.0])
        capped, _, capped_sleeps = self.make_client(
            [HttpResponse(429, {"Retry-After": "999"}), HttpResponse(200, {}, {})]
        )
        await capped.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(capped_sleeps, [999.0])

    async def test_d2_http_04_418_never_retries(self) -> None:
        client, transport, sleeps = self.make_client(
            [HttpResponse(418, {"Retry-After": "60"}), HttpResponse(200, {}, {})]
        )
        with self.assertRaises(IpBanned):
            await client.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(transport.calls, 1)
        self.assertEqual(sleeps, [])

        with self.assertRaises(IpBanned):
            await client.get_json("/fapi/v1/time", documented_weight=1)
        self.assertTrue(client._circuit.cancel_requested.is_set())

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
        for retry_fallback, ban_fallback in ((0, 60), (1, 0), (61, 60), (1, 3601)):
            with (
                self.subTest(retry=retry_fallback, ban=ban_fallback),
                self.assertRaises(ValueError),
            ):
                BinanceHttpClient(
                    transport=FakeTransport([]),
                    governor=RequestWeightGovernor(
                        limit=10, headroom=Decimal("0.2"), monotonic=MutableClock()
                    ),
                    max_retries=0,
                    retry_after_fallback_seconds=retry_fallback,
                    ip_ban_fallback_seconds=ban_fallback,
                )

    async def test_retry_after_invalid_header_and_case_insensitive_weight(self) -> None:
        client, _, sleeps = self.make_client(
            [HttpResponse(429, {"retry-after": "bad"}), HttpResponse(200, {}, {})]
        )
        self.assertEqual(await client.get_json("/fapi/v1/time", documented_weight=1), {})
        self.assertEqual(sleeps, [1.0])
        banned, _, _ = self.make_client([HttpResponse(418, {"Retry-After": "-1"})])
        with self.assertRaises(IpBanned) as context:
            await banned.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(context.exception.retry_after, 60.0)

    async def test_whole_batch_deadline_checked_before_sleep_and_request(self) -> None:
        client, transport, _ = self.make_client(
            [TransportFailure("reset"), HttpResponse(200, {}, {})]
        )
        clock = client._governor._monotonic
        deadline = BatchDeadline.after(0.5, monotonic=clock)
        with self.assertRaises(BatchDeadlineExceeded):
            await client.get_json("/fapi/v1/time", documented_weight=1, deadline=deadline)
        self.assertEqual(transport.calls, 0)
        expired = BatchDeadline.after(1, monotonic=clock)
        clock.now = 2  # type: ignore[attr-defined]
        with self.assertRaises(BatchDeadlineExceeded):
            await client.get_json("/fapi/v1/time", documented_weight=1, deadline=expired)

    async def test_slow_transport_is_cancelled_at_whole_batch_deadline(self) -> None:
        transport = ControlledTransport(request_timeout_seconds=0.005)
        clock = MutableClock()
        client = BinanceHttpClient(
            transport=transport,
            governor=RequestWeightGovernor(
                limit=10, headroom=Decimal("0.2"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=IpBanCircuit(monotonic=time.monotonic),
            request_timeout_seconds=0.005,
        )
        with self.assertRaises(BatchDeadlineExceeded):
            await client.get_json(
                "/fapi/v1/time",
                documented_weight=1,
                deadline=BatchDeadline.after(0.01),
            )
        self.assertTrue(transport.cancelled)

    async def test_concurrent_418_invalidates_inflight_success(self) -> None:
        clock = MutableClock()
        circuit = IpBanCircuit(monotonic=clock)
        governor = RequestWeightGovernor(
            limit=100, headroom=Decimal("0.2"), monotonic=clock, epoch_seconds=clock
        )
        slow_transport = ControlledTransport()
        slow = BinanceHttpClient(
            transport=slow_transport,
            governor=governor,
            max_retries=0,
            circuit=circuit,
        )
        banning = BinanceHttpClient(
            transport=FakeTransport([HttpResponse(418, {"Retry-After": "7200"})]),
            governor=governor,
            max_retries=0,
            circuit=circuit,
        )
        pending = asyncio.create_task(slow.get_json("/fapi/v1/time", documented_weight=1))
        await slow_transport.started.wait()
        with self.assertRaises(IpBanned) as ban:
            await banning.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(ban.exception.retry_after, 7200.0)
        slow_transport.release.set()
        with self.assertRaises(IpBanned):
            await pending
        self.assertTrue(slow_transport.cancelled)

    async def test_register_rechecks_generation_after_blocked_reserve(self) -> None:
        clock = MutableClock()
        circuit = IpBanCircuit(monotonic=clock)
        governor = BlockingGovernor(clock=clock)
        candidate_transport = FakeTransport([HttpResponse(200, {}, {"stale": True})])
        candidate = BinanceHttpClient(
            transport=candidate_transport,
            governor=governor,
            max_retries=0,
            circuit=circuit,
        )
        pending = asyncio.create_task(candidate.get_json("/fapi/v1/time", documented_weight=1))
        await governor.reserve_started.wait()
        banning = BinanceHttpClient(
            transport=FakeTransport([HttpResponse(418, {"Retry-After": "60"})]),
            governor=RequestWeightGovernor(
                limit=100, headroom=Decimal("0.2"), monotonic=clock, epoch_seconds=clock
            ),
            max_retries=0,
            circuit=circuit,
        )
        with self.assertRaises(IpBanned):
            await banning.get_json("/fapi/v1/time", documented_weight=1)
        governor.release_reserve.set()
        with self.assertRaises(IpBanned):
            await pending
        self.assertEqual(candidate_transport.calls, 0)

    async def test_concurrent_418_uses_longest_cooldown(self) -> None:
        clock = MutableClock()
        circuit = IpBanCircuit(monotonic=clock)
        governor = RequestWeightGovernor(
            limit=100, headroom=Decimal("0.2"), monotonic=clock, epoch_seconds=clock
        )
        gate = asyncio.Event()
        short_transport = GateResponseTransport(HttpResponse(418, {"Retry-After": "60"}), gate)
        long_transport = GateResponseTransport(HttpResponse(418, {"Retry-After": "7200"}), gate)
        short = BinanceHttpClient(
            transport=short_transport, governor=governor, max_retries=0, circuit=circuit
        )
        long = BinanceHttpClient(
            transport=long_transport, governor=governor, max_retries=0, circuit=circuit
        )
        short_task = asyncio.create_task(short.get_json("/fapi/v1/time", documented_weight=1))
        long_task = asyncio.create_task(long.get_json("/fapi/v1/time", documented_weight=1))
        await short_transport.started.wait()
        await long_transport.started.wait()
        gate.set()
        results = await asyncio.gather(short_task, long_task, return_exceptions=True)
        self.assertTrue(all(isinstance(result, IpBanned) for result in results))
        blocked = BinanceHttpClient(
            transport=FakeTransport([HttpResponse(200, {}, {})]),
            governor=governor,
            max_retries=0,
            circuit=circuit,
        )
        with self.assertRaises(IpBanned) as context:
            await blocked.get_json("/fapi/v1/time", documented_weight=1)
        self.assertEqual(context.exception.retry_after, 7200.0)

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
        invalid_urls = (
            "http://fapi.binance.com",
            "https://fapi.binance.com:444",
            "https://evil.example",
            "https://fapi.binance.com/",
        )
        for base_url in invalid_urls:
            with self.subTest(base_url=base_url), self.assertRaises(ValueError):
                HttpxTransport(base_url=base_url, timeout_seconds=1, concurrency=1)
        with patch("top_futures_notification_bot.binance_http.httpx.AsyncClient") as constructor:
            HttpxTransport(base_url="https://fapi.binance.com", timeout_seconds=1, concurrency=2)
        self.assertFalse(constructor.call_args.kwargs["trust_env"])

    def test_client_rejects_timeout_contract_mismatch(self) -> None:
        clock = MutableClock()
        with self.assertRaises(ValueError):
            BinanceHttpClient(
                transport=FakeTransport([], request_timeout_seconds=4),
                governor=RequestWeightGovernor(
                    limit=10, headroom=Decimal("0.2"), monotonic=clock, epoch_seconds=clock
                ),
                max_retries=0,
                request_timeout_seconds=5,
            )
