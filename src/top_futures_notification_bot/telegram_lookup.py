"""Read-only Futures lookups from the configured Telegram group."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .binance_http import BatchDeadline
from .orchestration import DeliveryPort
from .telegram import TelegramTransport

_COMMAND = re.compile(r"/([a-z0-9]{1,16}usdt)(?:@([a-z0-9_]{5,32}))?", re.I | re.ASCII)
_LOG = logging.getLogger("top_futures_notification_bot")


def lookup_symbol(update: dict[str, Any], chat_id: str, username: str) -> str | None:
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat, text = message.get("chat"), message.get("text")
    if (
        not isinstance(chat, dict)
        or str(chat.get("id")) != chat_id
        or chat.get("type") not in ("group", "supergroup")
        or not isinstance(text, str)
    ):
        return None
    match = _COMMAND.fullmatch(text.strip())
    if match is None or (match[2] and match[2].lower() != username.lower()):
        return None
    return match[1].upper()


class TelegramLookup:
    def __init__(
        self, *, token: str, chat_id: str, transport: TelegramTransport,
        delivery: DeliveryPort, lookup: Callable[[str, BatchDeadline], Awaitable[str]],
    ) -> None:
        self._base = f"https://api.telegram.org/bot{token}"
        self._chat_id, self._transport, self._delivery = chat_id, transport, delivery
        self._lookup = lookup

    async def run(self) -> None:
        offset = 0
        username = ""
        next_lookup = 0.0
        try:
            while True:
                try:
                    if not username:
                        identity = await self._request("getMe", {}, timeout=5)
                        username = identity["username"]
                    updates = await self._request(
                        "getUpdates",
                        {"offset": offset, "timeout": 20, "allowed_updates": ["message"]},
                        timeout=25,
                    )
                    for update in updates:
                        update_id = update["update_id"]
                        if update_id < offset:
                            continue
                        offset = update_id + 1
                        symbol = lookup_symbol(update, self._chat_id, username)
                        if symbol is None or time.monotonic() < next_lookup:
                            continue
                        if update["message"].get("date", 0) < time.time() - 120:
                            continue
                        next_lookup = time.monotonic() + 3
                        try:
                            message = await self._lookup(symbol, BatchDeadline.after(20))
                        except Exception as exc:
                            _LOG.warning("telegram_coin_lookup_failed error_type=%s",
                                         type(exc).__name__)
                            message = f"{symbol} · Tạm thời thiếu dữ liệu. Vui lòng thử lại."
                        await self._delivery.send(
                            (f"<b>[TRA CỨU]</b> {message}",), deadline=BatchDeadline.after(12)
                        )
                except Exception as exc:
                    _LOG.warning("telegram_lookup_poll_failed error_type=%s", type(exc).__name__)
                    await asyncio.sleep(10)
        finally:
            await self._transport.aclose()

    async def _request(self, method: str, payload: dict[str, Any], *, timeout: float) -> Any:
        response = await self._transport.post(
            f"{self._base}/{method}", json=payload, timeout=timeout
        )
        if (
            response.status_code != 200
            or not isinstance(response.payload, dict)
            or response.payload.get("ok") is not True
        ):
            raise RuntimeError(f"Telegram {method} failed ({response.status_code})")
        return response.payload["result"]
