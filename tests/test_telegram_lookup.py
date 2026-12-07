import asyncio
import time
from typing import Any

import pytest

from top_futures_notification_bot.binance_http import BatchDeadline
from top_futures_notification_bot.telegram import DeliveryResult, TelegramResponse
from top_futures_notification_bot.telegram_lookup import TelegramLookup, lookup_symbol


def update(text: str, chat_id: int = -123) -> dict[str, Any]:
    return {"update_id": 42, "message": {
        "chat": {"id": chat_id, "type": "supergroup"},
        "text": text, "date": int(time.time()),
    }}


def test_only_configured_group_and_bot_commands() -> None:
    assert lookup_symbol(update("/BTCUSDT"), "-123", "ExampleBot") == "BTCUSDT"
    assert lookup_symbol(update("/ethusdt@ExampleBot"), "-123", "ExampleBot") == "ETHUSDT"
    assert lookup_symbol(update("/BTCUSDT@OtherBot"), "-123", "ExampleBot") is None
    assert lookup_symbol(update("/BTCUSDT", -456), "-123", "ExampleBot") is None
    assert lookup_symbol(update("/BTCUSDT extra"), "-123", "ExampleBot") is None


def test_polling_responds_once_and_advances_offset() -> None:
    class FakeTransport:
        closed = False

        async def post(
            self, url: str, *, json: dict[str, Any], timeout: float,
        ) -> TelegramResponse:
            assert timeout > 0
            if url.endswith("/getMe"):
                result: Any = {"username": "ExampleBot"}
            elif json["offset"] == 0:
                assert url.endswith("/getUpdates")
                result = [update("/BTCUSDT"), update("/BTCUSDT")]
            else:
                assert json["offset"] == 43
                raise asyncio.CancelledError
            return TelegramResponse(200, {"ok": True, "result": result})

        async def aclose(self) -> None:
            self.closed = True

    class Delivery:
        def __init__(self) -> None:
            self.messages: list[str] = []

        async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
            assert deadline.remaining() > 0
            self.messages.extend(parts)
            return DeliveryResult(True, 1, 1)

    async def lookup(symbol: str, deadline: BatchDeadline) -> str:
        assert symbol == "BTCUSDT" and deadline.remaining() > 0
        return "BTCUSDT · Futures 5m"

    transport, delivery = FakeTransport(), Delivery()
    listener = TelegramLookup(
        token="test", chat_id="-123", transport=transport, delivery=delivery, lookup=lookup
    )
    with pytest.raises(asyncio.CancelledError):
        listener.run().send(None)
    assert transport.closed
    assert delivery.messages == ["<b>[TRA CỨU]</b> BTCUSDT · Futures 5m"]
