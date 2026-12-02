from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from top_futures_notification_bot.candle_metrics import (
    MetricError,
    calculate_candle_metrics,
    kline_coverage_passes,
    liquidity_gate,
)
from top_futures_notification_bot.domain import ReasonCode

from .helpers import load_json
from .kline_helpers import candle_series


class CandleMetricTests(unittest.TestCase):
    def test_d3_met_01_g01_uses_low_denominator(self) -> None:
        fixture = load_json("golden/g01_formula_guard.json")
        candles = list(candle_series())
        for index in range(60, 65):
            candles[index] = replace(
                candles[index],
                open=Decimal(fixture["current_open"] if index == 60 else "125"),
                high=Decimal(fixture["current_high"]),
                low=Decimal(fixture["current_low"]),
                close=Decimal(fixture["current_close"]),
            )
        metrics = calculate_candle_metrics(tuple(candles))
        self.assertEqual(metrics.swing_5m, Decimal(fixture["expected_swing_5m"]))
        self.assertEqual(metrics.return_5m, Decimal(fixture["expected_return_5m"]))
        self.assertEqual(metrics.position_5m, Decimal(fixture["expected_position_5m"]))

    def test_d3_met_02_position_flat_low_and_high(self) -> None:
        candles = list(candle_series())
        flat = tuple(
            replace(candle, high=Decimal("100"), low=Decimal("100"), close=Decimal("100"))
            if index >= 60
            else candle
            for index, candle in enumerate(candles)
        )
        with self.assertRaises(MetricError) as context:
            calculate_candle_metrics(flat)
        self.assertEqual(context.exception.reason, ReasonCode.INVALID_POSITION)
        for close, expected in ((Decimal("90"), Decimal("0")), (Decimal("110"), Decimal("100"))):
            modified = list(candles)
            for index in range(60, 65):
                modified[index] = replace(
                    modified[index], high=Decimal("110"), low=Decimal("90"), close=close
                )
            self.assertEqual(calculate_candle_metrics(tuple(modified)).position_5m, expected)

    def test_d3_met_03_g02_exact_baseline_medians_and_no_current_leakage(self) -> None:
        fixture = load_json("golden/g02_baseline_medians.json")
        candles = list(
            candle_series(
                baseline_window_volumes=fixture["baseline_window_volumes"],
                current_volume=fixture["current_volume"],
            )
        )
        for window, trades in enumerate(fixture["baseline_window_trades"]):
            for index in range(window * 5, window * 5 + 5):
                candles[index] = replace(candles[index], trade_count=trades // 5)
        for index in range(60, 65):
            candles[index] = replace(candles[index], trade_count=fixture["current_trades"] // 5)
        metrics = calculate_candle_metrics(tuple(candles))
        self.assertEqual(metrics.rvol, Decimal(str(fixture["expected_rvol"])))
        self.assertEqual(metrics.activity_ratio, Decimal(str(fixture["expected_activity"])))
        doubled = [
            replace(candle, quote_volume=candle.quote_volume * 2) if index >= 60 else candle
            for index, candle in enumerate(candles)
        ]
        self.assertEqual(calculate_candle_metrics(tuple(doubled)).rvol, metrics.rvol * 2)

    def test_d3_gate_boundaries_and_coverage_policy(self) -> None:
        metrics = calculate_candle_metrics(candle_series())
        for volume, expected in (
            ("99999", ReasonCode.LOW_5M_QUOTE_VOLUME),
            ("100000", None),
            ("100001", None),
        ):
            candidate = replace(metrics, volume_5m=Decimal(volume), trade_count_5m=200)
            self.assertEqual(
                liquidity_gate(
                    candidate, minimum_volume_5m=Decimal("100000"), minimum_trade_count_5m=200
                ),
                expected,
            )
        for trades, expected in ((199, ReasonCode.LOW_5M_TRADE_COUNT), (200, None), (201, None)):
            candidate = replace(metrics, volume_5m=Decimal("100000"), trade_count_5m=trades)
            self.assertEqual(
                liquidity_gate(
                    candidate, minimum_volume_5m=Decimal("100000"), minimum_trade_count_5m=200
                ),
                expected,
            )
        self.assertFalse(kline_coverage_passes(successful=899, attempted=1000))
        self.assertTrue(kline_coverage_passes(successful=900, attempted=1000))

    def test_property_swing_nonnegative_and_price_scale_invariant(self) -> None:
        base = list(candle_series())
        for step in range(1, 20):
            candles = tuple(
                replace(
                    candle,
                    open=Decimal(100 + step),
                    high=Decimal(110 + step),
                    low=Decimal(90 + step),
                    close=Decimal(100 + step),
                )
                for candle in base
            )
            metrics = calculate_candle_metrics(candles)
            scaled = tuple(
                replace(
                    candle,
                    open=candle.open * 10,
                    high=candle.high * 10,
                    low=candle.low * 10,
                    close=candle.close * 10,
                )
                for candle in candles
            )
            self.assertGreaterEqual(metrics.swing_5m, 0)
            self.assertEqual(calculate_candle_metrics(scaled).swing_5m, metrics.swing_5m)

    def test_invalid_baseline_and_count(self) -> None:
        with self.assertRaises(MetricError):
            calculate_candle_metrics(candle_series()[:-1])
        zero = tuple(replace(candle, quote_volume=Decimal("0")) for candle in candle_series())
        with self.assertRaises(MetricError) as context:
            calculate_candle_metrics(zero)
        self.assertEqual(context.exception.reason, ReasonCode.INVALID_BASELINE)
        for successful, attempted in ((0, 0), (-1, 10), (11, 10)):
            with self.assertRaises(ValueError):
                kline_coverage_passes(successful=successful, attempted=attempted)
