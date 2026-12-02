from __future__ import annotations

import unittest
from itertools import pairwise

from top_futures_notification_bot.scheduler import next_trigger_ms
from top_futures_notification_bot.time_window import FIVE_MINUTES_MS


class SchedulerTests(unittest.TestCase):
    def test_d7_sch_01_boundaries_hour_day_and_no_backfill(self) -> None:
        cases = (
            (299_999, 300_000, 310_000),
            (300_000, 600_000, 610_000),
            (3_599_999, 3_600_000, 3_610_000),
            (86_399_999, 86_400_000, 86_410_000),
        )
        for now, boundary, trigger in cases:
            self.assertEqual(next_trigger_ms(now, grace_seconds=10), (boundary, trigger))

    def test_d7_soak_01_accelerated_24h_unique_windows(self) -> None:
        now = 1_800_000_000_000
        windows = []
        for _ in range(288):
            as_of, trigger = next_trigger_ms(now, grace_seconds=10)
            windows.append(as_of)
            now = trigger
        self.assertEqual(len(windows), len(set(windows)))
        self.assertTrue(all(b - a == FIVE_MINUTES_MS for a, b in pairwise(windows)))
