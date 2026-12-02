from __future__ import annotations

import unittest
from decimal import Decimal

from top_futures_notification_bot.binance_core import fetch_batch_window
from top_futures_notification_bot.binance_http import (
    BatchDeadline,
    BinanceHttpClient,
    HttpResponse,
    IpBanCircuit,
)
from top_futures_notification_bot.weight import RequestWeightGovernor, WeightBudgetExceeded

from .test_binance_http import FakeTransport, MutableClock


class BinanceCoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_b01_syncs_governor_to_server_minute_despite_local_skew(self) -> None:
        clock = MutableClock()
        local_epoch = MutableClock()
        local_epoch.now = 10_000.0
        server_time_ms = 1_796_259_910_000
        governor = RequestWeightGovernor(
            limit=100,
            headroom=Decimal("0.2"),
            monotonic=clock,
            epoch_seconds=local_epoch,
        )
        client = BinanceHttpClient(
            transport=FakeTransport([HttpResponse(200, {}, {"serverTime": server_time_ms})]),
            governor=governor,
            max_retries=0,
            circuit=IpBanCircuit(monotonic=clock),
        )
        window = await fetch_batch_window(
            client=client,
            governor=governor,
            local_receive_time_ms=server_time_ms + 500,
            max_clock_skew_ms=1_000,
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertEqual(window.server_time_ms, server_time_ms)
        await governor.reserve(79)  # B01 weight 1 + 79 fills the usable budget.
        local_epoch.now = 99_999.0
        clock.now = 49.999
        with self.assertRaises(WeightBudgetExceeded):
            await governor.reserve(1)
        clock.now = 50.0  # server was at :10, so this is the next server :00.
        self.assertEqual((await governor.reserve(1)).used, 1)
