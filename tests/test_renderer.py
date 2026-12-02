from __future__ import annotations

import unittest
from datetime import UTC, datetime
from decimal import Decimal

from top_futures_notification_bot.renderer import (
    Report,
    render_admin_alert,
    render_heartbeat,
    render_report,
    split_html_blocks,
    utf16_units,
)
from top_futures_notification_bot.scoring import score_enriched_candidates
from top_futures_notification_bot.selection import MarketBreadth, MarketContext
from top_futures_notification_bot.state import ReportState

from .helpers import load_json
from .test_scoring import enriched

NOW = datetime.fromtimestamp(1_796_259_900, tz=UTC)


def context() -> MarketContext:
    return MarketContext(MarketBreadth(10, 5, 1, Decimal("1.2"), 3), None, None)


class RendererTests(unittest.TestCase):
    def report(self, count: int) -> Report:
        scored = tuple(
            score_enriched_candidates({f"S{i}": enriched(f"S{i}")})[f"S{i}"] for i in range(count)
        )
        projection = ReportState().project(tuple(item.symbol for item in scored))
        return Report(NOW, 500, 20, scored, projection.ranks, context())

    def test_d6_tg_01_zero_to_three_complete_fields_and_g05(self) -> None:
        heartbeat = render_heartbeat(as_of=NOW, universe_count=500, eligible_count=0)
        self.assertIn(load_json("golden/g05_heartbeat.json")["required"], heartbeat[0])
        for count in range(1, 4):
            text = "".join(render_report(self.report(count)))
            for required in (
                "Swing 1m/5m/15m",
                "Position 5m",
                "Trades:",
                "OI 5m:",
                "Funding:",
                "Basis:",
                "Last:",
                "Mark:",
                "Swing Rank",
                "Binance Futures",
                "không phải khuyến nghị",
            ):
                self.assertIn(required, text)
            self.assertEqual(text.count("Binance Futures"), count)

    def test_d6_tg_02_escape_unicode_and_admin_distinction(self) -> None:
        alert = render_admin_alert(code="<FAIL>", detail="bad & unsafe", partial_parts=1)[0]
        self.assertIn("&lt;FAIL&gt;", alert)
        self.assertIn("bad &amp; unsafe", alert)
        self.assertNotIn("Batch thành công", alert)
        self.assertEqual(utf16_units("🧪"), 2)

    def test_d6_tg_03_utf16_split_atomic_blocks(self) -> None:
        blocks = ("<b>header</b>", "<b>" + "🧪" * 35 + "</b>", "<i>" + "x" * 70 + "</i>")
        parts = split_html_blocks(blocks, limit=110)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(utf16_units(part) <= 110 for part in parts))
        self.assertTrue(all(part.startswith("<b>Part ") for part in parts))
        with self.assertRaises(ValueError):
            split_html_blocks(("<b>" + "x" * 200 + "</b>",), limit=100)

    def test_d6_pol_01_no_directional_or_order_language(self) -> None:
        output = " ".join(render_report(self.report(3))).upper()
        for forbidden in ("LONG NOW", "SHORT NOW", "BUY", "SELL"):
            self.assertNotIn(forbidden, output)
