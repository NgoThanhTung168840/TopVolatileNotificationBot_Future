from __future__ import annotations

import unittest

from top_futures_notification_bot.binance_http import ContractError
from top_futures_notification_bot.time_window import (
    BatchWindow,
    ClockSkewError,
    parse_server_time,
)


class BatchWindowTests(unittest.TestCase):
    def test_d2_http_01_server_time_contract(self) -> None:
        self.assertEqual(parse_server_time({"serverTime": 1_796_259_910_000}), 1_796_259_910_000)
        invalid_payloads: tuple[object, ...] = ({}, [], {"serverTime": "1796259910000"})
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ContractError):
                parse_server_time(payload)

    def test_d2_time_01_half_open_boundary(self) -> None:
        window = BatchWindow.from_server_time(
            server_time_ms=1_796_259_910_000,
            local_receive_time_ms=1_796_259_910_100,
            max_clock_skew_ms=2_000,
        )
        self.assertEqual(window.as_of_ms % 300_000, 0)
        self.assertEqual(window.as_of_ms - window.window_start_ms, 300_000)
        self.assertTrue(
            window.contains_candle(
                open_time_ms=window.as_of_ms - 60_000,
                close_time_ms=window.as_of_ms - 1,
            )
        )
        self.assertFalse(
            window.contains_candle(
                open_time_ms=window.as_of_ms,
                close_time_ms=window.as_of_ms + 59_999,
            )
        )

    def test_d2_time_01_hour_and_day_boundaries(self) -> None:
        for timestamp in (1_796_255_999_999, 1_796_256_000_000):
            with self.subTest(timestamp=timestamp):
                window = BatchWindow.from_server_time(
                    server_time_ms=timestamp,
                    local_receive_time_ms=timestamp,
                    max_clock_skew_ms=0,
                )
                self.assertEqual(window.as_of_ms % 300_000, 0)
                self.assertLessEqual(window.as_of_ms, timestamp)

    def test_d2_time_02_clock_skew(self) -> None:
        with self.assertRaises(ClockSkewError):
            BatchWindow.from_server_time(
                server_time_ms=1_796_259_910_000,
                local_receive_time_ms=1_796_259_920_001,
                max_clock_skew_ms=10_000,
            )
