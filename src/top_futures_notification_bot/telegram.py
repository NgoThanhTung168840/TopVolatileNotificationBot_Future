"""Sequential Telegram Bot API sender and transactional report delivery."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .binance_http import BatchDeadline, BatchDeadlineExceeded
from .endpoints import is_allowed_telegram_url
from .logging_utils import redact_text
from .state import ReportState, StateProjection


@dataclass(frozen=True, slots=True)
class TelegramResponse:
    status_code: int
    payload: Any


class TelegramTransport(Protocol):
    async def post(self, url: str, *, json: dict[str, Any], timeout: float) -> TelegramResponse: ...

    async def aclose(self) -> None: ...


class HttpxTelegramTransport:
    """Production Telegram transport; errors never include the token-bearing URL."""

    def __init__(self, *, timeout_seconds: float = 5) -> None:
        if timeout_seconds <= 0:
            raise ValueError("Telegram timeout must be positive")
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds), follow_redirects=False, trust_env=False
        )

    async def post(self, url: str, *, json: dict[str, Any], timeout: float) -> TelegramResponse:
        failure: RuntimeError | None = None
        try:
            response = await self._client.post(url, json=json, timeout=timeout)
        except httpx.TransportError:
            failure = RuntimeError("Telegram transport failed")
            response = None
        if failure is not None:
            raise failure
        assert response is not None
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None
        return TelegramResponse(response.status_code, payload)

    async def aclose(self) -> None:
        await self._client.aclose()


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    success: bool
    sent_parts: int
    total_parts: int
    failed_part: int | None = None
    ambiguous_timeout: bool = False
    error_code: str | None = None


class TelegramSender:
    """Timeout retries can duplicate a message because Telegram has no idempotency key."""

    def __init__(
        self,
        *,
        token: str,
        chat_id: str,
        transport: TelegramTransport,
        request_timeout_seconds: float = 5,
        max_retries: int = 2,
        sleep: Any = asyncio.sleep,
    ) -> None:
        if not token or not chat_id or request_timeout_seconds <= 0 or max_retries < 0:
            raise ValueError("invalid Telegram sender configuration")
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        if not is_allowed_telegram_url(self._url):
            raise ValueError("Telegram endpoint is not allowed")
        self._chat_id = chat_id
        self._transport = transport
        self._timeout = request_timeout_seconds
        self._max_retries = max_retries
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def send(self, parts: tuple[str, ...], *, deadline: BatchDeadline) -> DeliveryResult:
        if not parts:
            raise ValueError("Telegram delivery requires at least one part")
        sent = 0
        for index, text in enumerate(parts, 1):
            ambiguous = False
            for attempt in range(self._max_retries + 1):
                try:
                    remaining = deadline.remaining()
                    if remaining < self._timeout:
                        raise BatchDeadlineExceeded("insufficient Telegram request budget")
                    response = await asyncio.wait_for(
                        self._transport.post(
                            self._url,
                            json={
                                "chat_id": self._chat_id,
                                "text": text,
                                "parse_mode": "HTML",
                                "link_preview_options": {"is_disabled": True},
                                "disable_notification": False,
                            },
                            timeout=self._timeout,
                        ),
                        timeout=min(remaining, self._timeout),
                    )
                except TimeoutError:
                    ambiguous = True
                    if attempt == self._max_retries:
                        return DeliveryResult(False, sent, len(parts), index, True, "TIMEOUT")
                    continue
                except BatchDeadlineExceeded:
                    return DeliveryResult(False, sent, len(parts), index, ambiguous, "DEADLINE")
                except Exception:
                    return DeliveryResult(False, sent, len(parts), index, ambiguous, "TRANSPORT")
                payload = response.payload if isinstance(response.payload, dict) else {}
                if response.status_code == 200 and payload.get("ok") is True:
                    sent += 1
                    break
                retry_after = _retry_after(payload)
                if (
                    response.status_code == 429
                    and retry_after is not None
                    and attempt < self._max_retries
                ):
                    try:
                        deadline.ensure_delay_fits(retry_after)
                    except BatchDeadlineExceeded:
                        return DeliveryResult(
                            False, sent, len(parts), index, ambiguous, "RATE_LIMIT"
                        )
                    await self._sleep(retry_after)
                    continue
                return DeliveryResult(
                    False, sent, len(parts), index, ambiguous, f"HTTP_{response.status_code}"
                )
        return DeliveryResult(True, sent, len(parts))


def _retry_after(payload: dict[str, Any]) -> float | None:
    parameters = payload.get("parameters")
    if not isinstance(parameters, dict):
        return None
    value = parameters.get("retry_after")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


async def deliver_and_commit(
    *,
    sender: TelegramSender,
    parts: tuple[str, ...],
    state: ReportState,
    projection: StateProjection,
    deadline: BatchDeadline,
) -> DeliveryResult:
    result = await sender.send(parts, deadline=deadline)
    if result.success:
        state.commit(projection)
    return result


class AdminAlertCooldown:
    def __init__(
        self, seconds: float, *, secrets: tuple[str, ...] = (), monotonic: Any = time.monotonic
    ) -> None:
        if seconds <= 0:
            raise ValueError("cooldown must be positive")
        self._seconds, self._secrets, self._monotonic = seconds, secrets, monotonic
        self._next_by_fingerprint: dict[str, float] = {}

    def allow(self, fingerprint: str) -> bool:
        sanitized = redact_text(fingerprint, self._secrets)
        now = self._monotonic()
        if now < self._next_by_fingerprint.get(sanitized, 0.0):
            return False
        self._next_by_fingerprint[sanitized] = now + self._seconds
        return True
