"""Best-effort technical alert delivery with per-fingerprint cooldown."""

from __future__ import annotations

from .binance_http import BatchDeadline
from .renderer import AlertRedactionContext, render_admin_alert
from .telegram import AdminAlertCooldown, TelegramSender


class AdminRecovery:
    def __init__(
        self,
        *,
        sender: TelegramSender,
        cooldown: AdminAlertCooldown,
        redaction: AlertRedactionContext,
        timeout_seconds: float = 5,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("admin recovery timeout must be positive")
        self._sender, self._cooldown = sender, cooldown
        self._redaction, self._timeout = redaction, timeout_seconds

    async def alert(self, *, code: str, detail: str, partial_parts: int = 0) -> None:
        fingerprint = f"{code}:{detail}"
        if not self._cooldown.allow(fingerprint):
            return
        parts = render_admin_alert(
            code=code, detail=detail, partial_parts=partial_parts, redaction=self._redaction
        )
        await self._sender.send(parts, deadline=BatchDeadline.after(self._timeout))
