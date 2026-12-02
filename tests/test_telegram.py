from __future__ import annotations

import unittest
from typing import Any

from top_futures_notification_bot.binance_http import BatchDeadline
from top_futures_notification_bot.state import ReportState
from top_futures_notification_bot.telegram import (
    AdminAlertCooldown,
    TelegramResponse,
    TelegramSender,
    deliver_and_commit,
)

TOKEN = "123456:" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcd"


class Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


class Transport:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def post(self, url: str, *, json: dict[str, Any], timeout: float) -> TelegramResponse:
        self.calls.append((url, json))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        assert isinstance(response, TelegramResponse)
        return response

    async def aclose(self) -> None:
        return None


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    def sender(self, responses: list[Any], clock: Clock) -> tuple[TelegramSender, Transport]:
        transport = Transport(responses)
        return TelegramSender(
            token=TOKEN,
            chat_id="secret-chat",
            transport=transport,
            max_retries=2,
            request_timeout_seconds=1,
            sleep=clock.sleep,
        ), transport

    async def test_d6_tg_05_429_retries_only_current_part(self) -> None:
        clock = Clock()
        sender, transport = self.sender(
            [
                TelegramResponse(200, {"ok": True}),
                TelegramResponse(429, {"ok": False, "parameters": {"retry_after": 2}}),
                TelegramResponse(200, {"ok": True}),
            ],
            clock,
        )
        result = await sender.send(
            ("one", "two"), deadline=BatchDeadline.after(10, monotonic=clock)
        )
        self.assertTrue(result.success)
        self.assertEqual(result.sent_parts, 2)
        self.assertEqual([call[1]["text"] for call in transport.calls], ["one", "two", "two"])
        self.assertTrue(all(call[1]["parse_mode"] == "HTML" for call in transport.calls))
        self.assertTrue(all(TOKEN in call[0] for call in transport.calls))

    async def test_d6_state_03_partial_failure_and_heartbeat_commit(self) -> None:
        clock = Clock()
        state = ReportState()
        initial = state.project(("OLD",))
        state.commit(initial)
        sender, _ = self.sender(
            [TelegramResponse(200, {"ok": True}), TelegramResponse(500, {"ok": False})], clock
        )
        result = await deliver_and_commit(
            sender=sender,
            parts=("one", "two"),
            state=state,
            projection=state.project(("NEW",)),
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertFalse(result.success)
        self.assertEqual((result.sent_parts, result.failed_part), (1, 2))
        self.assertIn("OLD", state.committed)
        success, _ = self.sender([TelegramResponse(200, {"ok": True})], clock)
        result = await deliver_and_commit(
            sender=success,
            parts=("heartbeat",),
            state=state,
            projection=state.project(()),
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertTrue(result.success)
        self.assertEqual(dict(state.committed), {})

    async def test_timeout_is_marked_ambiguous_and_does_not_commit(self) -> None:
        clock = Clock()
        state = ReportState()
        sender, _ = self.sender([TimeoutError(), TimeoutError(), TimeoutError()], clock)
        result = await deliver_and_commit(
            sender=sender,
            parts=("one",),
            state=state,
            projection=state.project(("X",)),
            deadline=BatchDeadline.after(10, monotonic=clock),
        )
        self.assertFalse(result.success)
        self.assertTrue(result.ambiguous_timeout)
        self.assertEqual(dict(state.committed), {})
        rendered = repr(result)
        self.assertNotIn(TOKEN, rendered)
        self.assertNotIn("secret-chat", rendered)

    def test_admin_alert_cooldown(self) -> None:
        clock = Clock()
        cooldown = AdminAlertCooldown(10, secrets=(TOKEN,), monotonic=clock)
        self.assertTrue(cooldown.allow(f"timeout {TOKEN}"))
        self.assertFalse(cooldown.allow(f"timeout {TOKEN}"))
        self.assertTrue(cooldown.allow("different failure"))
        clock.value = 9.999
        self.assertFalse(cooldown.allow(f"timeout {TOKEN}"))
        clock.value = 10
        self.assertTrue(cooldown.allow("timeout <redacted>"))
