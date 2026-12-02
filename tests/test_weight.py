from __future__ import annotations

import unittest
from decimal import Decimal

from top_futures_notification_bot.weight import RequestWeightGovernor, WeightBudgetExceeded


class MutableClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class WeightTests(unittest.IsolatedAsyncioTestCase):
    async def test_exchange_limit_reconciliation_preserves_usage_and_headroom(self) -> None:
        clock = MutableClock()
        governor = RequestWeightGovernor(
            limit=2400, headroom=Decimal("0.25"), monotonic=clock, epoch_seconds=clock
        )
        await governor.reserve(100)
        lowered = await governor.update_limit(1200)
        self.assertEqual((lowered.limit, lowered.used, lowered.usable), (1200, 100, 900))
        raised = await governor.update_limit(3000)
        self.assertEqual((raised.limit, raised.used, raised.usable), (3000, 100, 2250))

    async def test_d2_wgt_01_headroom_and_retry_accounting(self) -> None:
        clock = MutableClock()
        governor = RequestWeightGovernor(limit=100, headroom=Decimal("0.25"), monotonic=clock)
        snapshot = await governor.reserve(40)
        self.assertEqual(snapshot.usable, 75)
        self.assertEqual(snapshot.remaining, 35)
        await governor.reserve(35)
        with self.assertRaises(WeightBudgetExceeded):
            await governor.reserve(1)

    async def test_runtime_header_can_raise_observed_usage(self) -> None:
        clock = MutableClock()
        governor = RequestWeightGovernor(limit=100, headroom=Decimal("0.25"), monotonic=clock)
        await governor.reserve(1)
        snapshot = await governor.observe_used_weight("50")
        self.assertEqual(snapshot.used, 50)
        self.assertEqual((await governor.observe_used_weight("bad")).used, 50)
        self.assertEqual((await governor.observe_used_weight("-1")).used, 50)
        self.assertEqual((await governor.observe_used_weight(None)).used, 50)

    async def test_d2_wgt_01_realistic_batch_and_projected_retries(self) -> None:
        governor = RequestWeightGovernor(
            limit=2400, headroom=Decimal("0.25"), monotonic=MutableClock()
        )
        # One time call, exchangeInfo, all-symbol ticker and 600 weight-1 detail calls.
        snapshot = await governor.reserve(1 + 1 + 40 + 600)
        self.assertEqual(snapshot.used, 642)
        self.assertEqual(snapshot.usable, 1800)
        with self.assertRaises(WeightBudgetExceeded):
            await governor.reserve(1200)

    async def test_invalid_governor_inputs_and_suspension(self) -> None:
        clock = MutableClock()
        for limit, headroom in ((0, Decimal("0.25")), (1, Decimal("0")), (1, Decimal("1"))):
            with self.subTest(limit=limit, headroom=headroom), self.assertRaises(ValueError):
                RequestWeightGovernor(limit=limit, headroom=headroom, monotonic=clock)
        governor = RequestWeightGovernor(limit=10, headroom=Decimal("0.2"), monotonic=clock)
        with self.assertRaises(ValueError):
            await governor.reserve(-1)
        with self.assertRaises(ValueError):
            await governor.suspend(-1)
        await governor.suspend(2)
        self.assertEqual(await governor.suspension_delay(), 2)

    async def test_minute_boundary_resets_and_reconciles_header(self) -> None:
        clock = MutableClock()
        clock.now = 105.0  # starts at epoch minute :45
        governor = RequestWeightGovernor(
            limit=100,
            headroom=Decimal("0.2"),
            monotonic=clock,
            epoch_seconds=clock,
        )
        await governor.reserve(70)
        clock.now = 119.999
        with self.assertRaises(WeightBudgetExceeded):
            await governor.reserve(11)
        clock.now = 120.0
        self.assertEqual((await governor.reserve(11)).used, 11)
        self.assertEqual((await governor.observe_used_weight("27")).used, 27)
        clock.now = 180.0
        self.assertEqual((await governor.snapshot()).used, 0)

    async def test_server_time_sync_ignores_skewed_local_epoch(self) -> None:
        monotonic = MutableClock()
        local_epoch = MutableClock()
        local_epoch.now = 10_000.0
        governor = RequestWeightGovernor(
            limit=100,
            headroom=Decimal("0.2"),
            monotonic=monotonic,
            epoch_seconds=local_epoch,
        )
        await governor.synchronize_server_time(125_000)  # server is at minute 2:05
        await governor.reserve(70)
        local_epoch.now = 99_999.0  # local wall-clock skew must not reset the server window
        monotonic.now = 54.999
        with self.assertRaises(WeightBudgetExceeded):
            await governor.reserve(11)
        monotonic.now = 55.0  # server-derived 3:00 boundary
        self.assertEqual((await governor.reserve(11)).used, 11)
        with self.assertRaises(ValueError):
            await governor.synchronize_server_time(0)
