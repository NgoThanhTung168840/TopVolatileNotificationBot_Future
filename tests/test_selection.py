from __future__ import annotations

import random
import unittest
from dataclasses import replace
from decimal import Decimal

from top_futures_notification_bot.book import BookSnapshot
from top_futures_notification_bot.candle_metrics import calculate_candle_metrics
from top_futures_notification_bot.percentiles import average_rank_percentiles
from top_futures_notification_bot.selection import (
    PreliminaryCandidate,
    UniverseCandidate,
    build_market_context,
    score_universe,
    select_preliminary,
)

from .helpers import load_json
from .kline_helpers import candle_series


def metrics(*, swing: int, rvol: str = "1", activity: str = "1", volume: int = 1000, ret: int = 0):  # type: ignore[no-untyped-def]
    base = calculate_candle_metrics(candle_series())
    return replace(
        base,
        swing_5m=Decimal(swing),
        rvol=Decimal(rvol),
        activity_ratio=Decimal(activity),
        volume_5m=Decimal(volume),
        return_5m=Decimal(ret),
    )


def snapshot(symbol: str) -> BookSnapshot:
    return BookSnapshot(
        symbol,
        Decimal("100"),
        Decimal("10"),
        Decimal("100"),
        Decimal("10"),
        1_796_259_900_000,
        Decimal("0"),
        Decimal("1000"),
    )


class PercentileTests(unittest.TestCase):
    def test_d4_pct_01_exact_edge_cases(self) -> None:
        self.assertEqual(average_rank_percentiles({"A": Decimal("1")}), {"A": Decimal("50")})
        self.assertEqual(
            average_rank_percentiles({"A": Decimal("1"), "B": Decimal("2")}),
            {"A": Decimal("0"), "B": Decimal("100")},
        )
        tied = average_rank_percentiles({key: Decimal("1") for key in "ABC"})
        self.assertEqual(set(tied.values()), {Decimal("50")})
        mixed = average_rank_percentiles(
            {"A": Decimal("1"), "B": Decimal("2"), "C": Decimal("2"), "D": Decimal("4")}
        )
        self.assertEqual(
            mixed, {"A": Decimal("0"), "B": Decimal("50"), "C": Decimal("50"), "D": Decimal("100")}
        )

    def test_d4_pct_02_shuffle_and_outlier_bounds(self) -> None:
        items = [(f"S{i}", Decimal(i if i < 20 else 1_000_000)) for i in range(21)]
        expected = average_rank_percentiles(dict(items))
        random.Random(42).shuffle(items)
        self.assertEqual(average_rank_percentiles(dict(items)), expected)
        self.assertTrue(all(Decimal("0") <= value <= Decimal("100") for value in expected.values()))
        self.assertEqual(average_rank_percentiles({}), {})


class SelectionTests(unittest.TestCase):
    def preliminary(
        self, symbol: str, score: int, swing: int, volume: int = 1000
    ) -> PreliminaryCandidate:
        metric = metrics(swing=swing, volume=volume)
        return PreliminaryCandidate(
            symbol,
            metric,
            snapshot(symbol),
            Decimal("0"),
            Decimal("0"),
            Decimal("0"),
            Decimal("0"),
            Decimal("0"),
            Decimal(score),
            1,
        )

    def test_preliminary_requires_valid_swing_1m_and_15m_percentiles(self) -> None:
        candidate = self.preliminary("A", 50, 10)
        for invalid in (Decimal("NaN"), Decimal("-1")):
            with (
                self.subTest(field="swing_1m_percentile", invalid=invalid),
                self.assertRaises(ValueError),
            ):
                replace(candidate, swing_1m_percentile=invalid)
        for invalid in (Decimal("101"), Decimal("Infinity")):
            with (
                self.subTest(field="swing_15m_percentile", invalid=invalid),
                self.assertRaises(ValueError),
            ):
                replace(candidate, swing_15m_percentile=invalid)
        with self.assertRaises(TypeError):
            PreliminaryCandidate(  # type: ignore[call-arg]
                symbol="A",
                metrics=candidate.metrics,
                book=candidate.book,
                swing_5m_percentile=Decimal("0"),
                rvol_percentile=Decimal("0"),
                activity_percentile=Decimal("0"),
                preliminary_score=Decimal("0"),
                swing_rank=1,
            )

    def test_d4_sel_01_swing_outlier_is_supplemental(self) -> None:
        fixture = load_json("golden/g03_selection.json")
        candidates = {
            f"S{i:02d}USDT": self.preliminary(f"S{i:02d}USDT", 100 - i, i) for i in range(24)
        }
        outlier = fixture["outlier_symbol"]
        candidates[outlier] = self.preliminary(outlier, 0, 999)
        selected = select_preliminary(candidates)
        self.assertEqual(len(selected), 20)
        self.assertIn(outlier, {candidate.symbol for candidate in selected})
        self.assertNotIn(outlier, {candidate.symbol for candidate in selected[:15]})

    def test_d4_sel_02_dedupe_ties_small_and_deterministic(self) -> None:
        candidates = {symbol: self.preliminary(symbol, 50, 10, 1000) for symbol in ("C", "A", "B")}
        first = select_preliminary(candidates)
        shuffled = dict(reversed(tuple(candidates.items())))
        self.assertEqual([item.symbol for item in first], ["A", "B", "C"])
        self.assertEqual(first, select_preliminary(shuffled))
        self.assertEqual(len({item.symbol for item in first}), len(first))
        self.assertEqual(select_preliminary(candidates, composite_count=0, swing_count=0), ())

    def test_scoring_and_swing_rank_are_universe_based(self) -> None:
        universe = {
            symbol: UniverseCandidate(symbol, metrics(swing=swing, volume=volume), snapshot(symbol))
            for symbol, swing, volume in (("B", 2, 100), ("A", 2, 200), ("C", 1, 999))
        }
        scored = score_universe(universe)
        self.assertEqual(scored["A"].swing_rank, 1)
        self.assertEqual(scored["B"].swing_rank, 2)
        self.assertEqual(scored["C"].swing_rank, 3)
        self.assertEqual(scored["A"].preliminary_score, Decimal("62.5000"))
        self.assertTrue(
            all(
                Decimal("0") <= item.preliminary_score <= Decimal("100") for item in scored.values()
            )
        )

    def test_d4_ctx_01_breadth_and_missing_btc_eth(self) -> None:
        fixture = load_json("golden/g07_market_breadth.json")
        candidates = {}
        for index, (ret, swing, rvol) in enumerate(
            zip(fixture["returns"], fixture["swings"], fixture["rvols"], strict=True)
        ):
            symbol = f"S{index}"
            candidate = UniverseCandidate(
                symbol, metrics(swing=swing, rvol=str(rvol), ret=ret), snapshot(symbol)
            )
            candidates[symbol] = candidate
        scored = score_universe(candidates)
        context = build_market_context(
            scored, all_candle_metrics={"BTCUSDT": metrics(swing=9, ret=1)}
        )
        expected = fixture["expected"]
        self.assertEqual(
            (context.breadth.up, context.breadth.down, context.breadth.flat),
            (expected["up"], expected["down"], expected["flat"]),
        )
        self.assertEqual(context.breadth.median_swing_5m, Decimal(expected["median_swing"]))
        self.assertEqual(context.breadth.rvol_above_two, expected["rvol_above_two"])
        self.assertIsNotNone(context.btc)
        self.assertIsNone(context.eth)

    def test_empty_universe_is_defined_heartbeat_success(self) -> None:
        self.assertEqual(score_universe({}), {})
        self.assertEqual(select_preliminary({}), ())
        context = build_market_context({}, all_candle_metrics={})
        self.assertEqual(
            (context.breadth.up, context.breadth.down, context.breadth.flat),
            (0, 0, 0),
        )
        self.assertIsNone(context.breadth.median_swing_5m)
        self.assertEqual(context.breadth.rvol_above_two, 0)
        self.assertIsNone(context.btc)
        self.assertIsNone(context.eth)
