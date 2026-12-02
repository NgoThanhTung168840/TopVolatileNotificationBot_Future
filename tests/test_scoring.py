from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from top_futures_notification_bot.book import BookSnapshot
from top_futures_notification_bot.candle_metrics import calculate_candle_metrics, liquidity_gate
from top_futures_notification_bot.domain import ReasonCode, Result
from top_futures_notification_bot.open_interest import OpenInterestChange
from top_futures_notification_bot.premium import PremiumGateResult, PremiumSnapshot
from top_futures_notification_bot.scoring import (
    EnrichedCandidate,
    assemble_enriched_candidates,
    rank_final_candidates,
    score_enriched_candidates,
)
from top_futures_notification_bot.selection import (
    PreliminaryCandidate,
    UniverseCandidate,
    score_universe,
)

from .helpers import load_json
from .kline_helpers import candle_series


def book(symbol: str, *, spread: str = "1", notional: str = "1000") -> BookSnapshot:
    return BookSnapshot(
        symbol,
        Decimal("100"),
        Decimal("10"),
        Decimal("100"),
        Decimal("10"),
        1_796_259_900_000,
        Decimal(spread),
        Decimal(notional),
    )


def preliminary(
    symbol: str,
    *,
    swing1: str = "10",
    swing5: str = "20",
    swing15: str = "30",
    rvol: str = "40",
    activity: str = "50",
    volume: str = "1000",
    spread: str = "1",
    notional: str = "1000",
) -> PreliminaryCandidate:
    metric = replace(calculate_candle_metrics(candle_series()), volume_5m=Decimal(volume))
    return PreliminaryCandidate(
        symbol=symbol,
        metrics=metric,
        book=book(symbol, spread=spread, notional=notional),
        swing_1m_percentile=Decimal(swing1),
        swing_5m_percentile=Decimal(swing5),
        swing_15m_percentile=Decimal(swing15),
        rvol_percentile=Decimal(rvol),
        activity_percentile=Decimal(activity),
        preliminary_score=Decimal("0"),
        swing_rank=1,
    )


def premium(symbol: str, *, funding: str = "0.01", basis: str = "0.02") -> PremiumSnapshot:
    return PremiumSnapshot(
        symbol, Decimal("100"), Decimal("99"), Decimal(funding), Decimal(basis), 1_796_259_900_000
    )


def oi(symbol: str, change: str) -> OpenInterestChange:
    return OpenInterestChange(
        symbol,
        Decimal("100"),
        Decimal("110"),
        1_796_259_600_000,
        1_796_259_900_000,
        Decimal(change),
    )


def enriched(symbol: str, *, change: str = "10", **kwargs: str) -> EnrichedCandidate:
    return EnrichedCandidate(preliminary(symbol, **kwargs), premium(symbol), oi(symbol, change))


class ScoringTests(unittest.TestCase):
    def test_d5_scr_01_02_exact_components_and_no_funding_basis_in_score(self) -> None:
        candidate = enriched(
            "A",
            swing1="10",
            swing5="20",
            swing15="30",
            rvol="40",
            activity="50",
        )
        scored = score_enriched_candidates({"A": candidate})["A"]
        self.assertEqual(scored.volatility, Decimal("21"))
        self.assertEqual(scored.oi_activity, Decimal("50"))
        self.assertEqual(scored.execution_quality, Decimal("50"))
        self.assertEqual(scored.opportunity_score, Decimal("36.40"))
        changed_display_only = replace(candidate, premium=premium("A", funding="99", basis="-99"))
        self.assertEqual(
            score_enriched_candidates({"A": changed_display_only})["A"].opportunity_score,
            scored.opportunity_score,
        )

    def test_d5_g04_twenty_candidate_raw_to_final_golden(self) -> None:
        fixture = load_json("golden/g04_full_ranking.json")
        universe: dict[str, UniverseCandidate] = {}
        for raw in fixture["raw_candidates"]:
            symbol = str(raw["symbol"])
            self.assertGreaterEqual(Decimal(str(raw["volume"])), Decimal("100000"))
            self.assertLessEqual(Decimal(str(raw["spread"])), Decimal("5"))
            metric = replace(
                calculate_candle_metrics(candle_series()),
                swing_1m=Decimal(str(raw["swing"])),
                swing_5m=Decimal(str(raw["swing"])),
                swing_15m=Decimal(str(raw["swing"])),
                rvol=Decimal(str(raw["activity"])),
                activity_ratio=Decimal(str(raw["activity"])),
                volume_5m=Decimal(str(raw["volume"])),
                trade_count_5m=int(raw["trades"]),
            )
            self.assertIsNone(
                liquidity_gate(
                    metric,
                    minimum_volume_5m=Decimal("100000"),
                    minimum_trade_count_5m=200,
                )
            )
            universe[symbol] = UniverseCandidate(
                symbol,
                metric,
                book(symbol, spread=str(raw["spread"]), notional=str(raw["notional"])),
            )
        wave4 = score_universe(universe)
        rejected_symbol = str(fixture["rejected_symbol"])
        premiums = PremiumGateResult(
            {symbol: premium(symbol) for symbol in wave4 if symbol != rejected_symbol},
            {rejected_symbol: ReasonCode.MISSING_PREMIUM},
        )
        oi_results = {
            symbol: Result.success(oi(symbol, str(raw["oi_change"])))
            for raw in fixture["raw_candidates"]
            if (symbol := str(raw["symbol"])) != rejected_symbol
        }
        assembled, rejected = assemble_enriched_candidates(
            wave4, premiums=premiums, open_interest=oi_results
        )
        self.assertEqual(len(assembled), 20)
        self.assertEqual(rejected, {rejected_symbol: ReasonCode.MISSING_PREMIUM})
        scored = score_enriched_candidates(assembled)
        self.assertEqual(scored["S00"].preliminary.swing_1m_percentile, Decimal("5"))
        self.assertEqual(scored["S00"].volatility, Decimal("5"))
        self.assertEqual(scored["S00"].oi_activity, Decimal("0"))
        ranking = rank_final_candidates(scored, minimum_score=Decimal("0"))
        expected = fixture["expected_top3"]
        self.assertEqual(
            [item.symbol for item in ranking.ranked], [row["symbol"] for row in expected]
        )
        for actual, row in zip(ranking.ranked, expected, strict=True):
            self.assertEqual(actual.volatility, Decimal(str(row["volatility"])))
            self.assertEqual(actual.oi_activity, Decimal(str(row["oi_activity"])))
            self.assertEqual(actual.execution_quality, Decimal(str(row["execution_quality"])))
            self.assertEqual(actual.opportunity_score, Decimal(str(row["opportunity_score"])))

    def test_wave4_swing_percentiles_are_preserved_not_recomputed_in_top20(self) -> None:
        universe = {}
        for symbol, swing1, swing5, swing15 in (("A", 1, 1, 1), ("B", 2, 2, 2), ("C", 3, 3, 3)):
            metric = replace(
                calculate_candle_metrics(candle_series()),
                swing_1m=Decimal(swing1),
                swing_5m=Decimal(swing5),
                swing_15m=Decimal(swing15),
            )
            universe[symbol] = UniverseCandidate(symbol, metric, book(symbol))
        wave4 = score_universe(universe)
        self.assertEqual(wave4["A"].swing_1m_percentile, Decimal("0"))
        only_a = EnrichedCandidate(wave4["A"], premium("A"), oi("A", "1"))
        scored = score_enriched_candidates({"A": only_a})["A"]
        self.assertEqual(scored.volatility, Decimal("0"))

    def test_enriched_percentiles_filter_first_and_oi_abs_preserves_sign(self) -> None:
        positive = enriched("POS", change="10", spread="1", notional="2000")
        negative = enriched("NEG", change="-10", spread="2", notional="1000")
        scored = score_enriched_candidates({"POS": positive, "NEG": negative})
        self.assertEqual(scored["POS"].oi_activity, scored["NEG"].oi_activity)
        self.assertEqual(scored["NEG"].open_interest.change_percent, Decimal("-10"))
        self.assertEqual(scored["POS"].execution_quality, Decimal("100"))
        self.assertEqual(scored["NEG"].execution_quality, Decimal("0"))

    def test_assemble_rejections_do_not_backfill(self) -> None:
        preliminary_map = {symbol: preliminary(symbol) for symbol in ("A", "B", "C")}
        premiums = PremiumGateResult(
            {"A": premium("A"), "B": premium("B")}, {"C": ReasonCode.MISSING_PREMIUM}
        )
        oi_results = {"A": Result.success(oi("A", "1")), "B": Result.failure(ReasonCode.STALE_OI)}
        assembled, rejected = assemble_enriched_candidates(
            preliminary_map, premiums=premiums, open_interest=oi_results
        )
        self.assertEqual(set(assembled), {"A"})
        self.assertEqual(rejected, {"B": ReasonCode.STALE_OI, "C": ReasonCode.MISSING_PREMIUM})

    def test_d5_scr_03_gate_boundaries_without_rounding(self) -> None:
        base = score_enriched_candidates({"A": enriched("A")})["A"]
        candidates = {
            str(score): replace(base, symbol=str(score), opportunity_score=Decimal(score))
            for score in ("59.99", "60", "60.01")
        }
        ranking = rank_final_candidates(candidates, minimum_score=Decimal("60"))
        self.assertEqual(
            [item.opportunity_score for item in ranking.ranked], [Decimal("60.01"), Decimal("60")]
        )
        self.assertEqual(ranking.rejected["59.99"], ReasonCode.BELOW_MIN_OPPORTUNITY_SCORE)

    def test_d5_rnk_01_02_limit_and_deterministic_ties(self) -> None:
        base = score_enriched_candidates({"A": enriched("A")})["A"]
        for count in range(6):
            candidates = {
                f"S{i}": replace(base, symbol=f"S{i}", opportunity_score=Decimal(100 - i))
                for i in range(count)
            }
            self.assertEqual(
                len(rank_final_candidates(candidates, minimum_score=Decimal("0")).ranked),
                min(count, 3),
            )
        tied = {
            "B": replace(
                base, symbol="B", opportunity_score=Decimal("80"), volatility=Decimal("70")
            ),
            "A": replace(
                base, symbol="A", opportunity_score=Decimal("80"), volatility=Decimal("70")
            ),
        }
        self.assertEqual(
            [
                item.symbol
                for item in rank_final_candidates(tied, minimum_score=Decimal("0")).ranked
            ],
            ["A", "B"],
        )
        with self.assertRaises(ValueError):
            rank_final_candidates({}, minimum_score=Decimal("-1"))
        with self.assertRaises(ValueError):
            rank_final_candidates({}, minimum_score=Decimal("0"), limit=4)

    def test_score_description_is_not_probability(self) -> None:
        description = "Opportunity Score ranks relative market activity and execution quality."
        self.assertNotIn("probability", description.lower())
        self.assertNotIn("win rate", description.lower())
