from __future__ import annotations

import inspect
import unittest
from datetime import UTC, datetime
from decimal import Decimal

from top_futures_notification_bot.renderer import (
    AlertRedactionContext,
    Report,
    render_admin_alert,
    render_heartbeat,
    render_report,
    split_html_blocks,
    utf16_units,
)
from top_futures_notification_bot.scoring import score_enriched_candidates
from top_futures_notification_bot.selection import CandleContext, MarketBreadth, MarketContext
from top_futures_notification_bot.state import ReportState

from .helpers import load_json
from .test_scoring import enriched

NOW = datetime.fromtimestamp(1_796_259_900, tz=UTC)
REDACTION = AlertRedactionContext("123456:" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcd", "main-chat")


def context() -> MarketContext:
    return MarketContext(
        MarketBreadth(10, 5, 1, Decimal("1.2"), 3),
        CandleContext(Decimal("-0.42"), Decimal("1.25"), Decimal("2.70")),
        None,
    )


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
        with self.assertRaises(ValueError):
            render_report(self.report(0))
        for count in range(1, 4):
            text = "".join(render_report(self.report(count)))
            self.assertTrue(text.startswith("<b>[TOP 5M]</b>\n\n<b>#1 "))
            for removed_header in (
                "TOP ALTCOIN FUTURES", "Universe", "Eligible", "Quan sát dữ liệu",
            ):
                self.assertNotIn(removed_header, text)
            self.assertNotIn("BTC Return", text)
            self.assertNotIn("ETH Return", text)
            for required in (
                "Swing 1/5/15m",
                "Ret 5m",
                "RVOL",
                "Activity",
                "OI",
                "Funding",
                "/ 8h",
                "Spread",
                "Price",
                "Binance Futures",
            ):
                self.assertIn(required, text)
            for removed in ("Position 5m", "Trades:", "Basis:", "Mark:", "Top book:"):
                self.assertNotIn(removed, text)
            self.assertEqual(text.count("Binance Futures"), count)

    def test_d6_tg_02_escape_unicode_and_admin_distinction(self) -> None:
        alert = render_admin_alert(
            code="<FAIL>", detail="bad & unsafe", redaction=REDACTION, partial_parts=1
        )[0]
        self.assertIn("&lt;FAIL&gt;", alert)
        self.assertIn("bad &amp; unsafe", alert)
        self.assertNotIn("Batch thành công", alert)
        self.assertEqual(utf16_units("🧪"), 2)

    def test_admin_alert_redacts_and_splits_long_unicode_without_cut_entity(self) -> None:
        token = "123456:" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcd"
        chat_id = "987654321"
        admin_chat_id = "admin-24680"
        detail = (
            f"https://api.telegram.org/bot{token}/sendMessage chat={chat_id} & "
            + "🧪<unsafe>" * 700
        )
        parts = render_admin_alert(
            code=f"ERR-{token}-{admin_chat_id}",
            detail=detail + f" admin={admin_chat_id}",
            partial_parts=1,
            redaction=AlertRedactionContext(token, chat_id, admin_chat_id),
        )
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(utf16_units(part) <= 4096 for part in parts))
        joined = "".join(parts)
        self.assertNotIn(token, joined)
        self.assertNotIn(chat_id, joined)
        self.assertNotIn(admin_chat_id, joined)
        self.assertNotIn("<unsafe>", joined)
        self.assertIn("&lt;unsafe&gt;", joined)

    def test_admin_redaction_context_is_required_and_validated(self) -> None:
        parameter = inspect.signature(render_admin_alert).parameters["redaction"]
        self.assertIs(parameter.default, inspect.Parameter.empty)
        for arguments in (("", "main", None), ("token", "", None), ("token", "main", " ")):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                AlertRedactionContext(*arguments)

        token = "123456:" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcd"
        context = AlertRedactionContext(token, "main-13579", "admin-24680")
        rendered = repr(context)
        for secret in (token, "main-13579", "admin-24680"):
            self.assertNotIn(secret, rendered)
        self.assertEqual(rendered, "AlertRedactionContext(<redacted>)")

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
