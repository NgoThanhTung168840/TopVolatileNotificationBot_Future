"""Neutral Telegram presentation and transactional delivery for trend alerts."""

from __future__ import annotations

import html
import math
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .binance_http import BatchDeadline
from .telegram import DeliveryResult, TelegramSender
from .trend_features import TrendDirection
from .trend_state import TrendLifecycleState, TrendStateStore
from .trend_verifier import TrendVerification

FORBIDDEN_TERMS = ("LONG", "SHORT", "BUY", "SELL")


def render_trend_alert(
    item: TrendVerification, *, timezone: str = "Asia/Bangkok"
) -> tuple[str, ...]:
    symbol = item.candidate.symbol
    if not symbol.isupper() or not symbol.isalnum():
        raise ValueError("invalid symbol")
    numbers = (
        item.score.score,
        item.execution.last_price,
        item.execution.mark_price,
        item.execution.spread_bps,
    )
    if any(not math.isfinite(value) for value in numbers):
        raise ValueError("alert values must be finite")
    direction = "TĂNG" if item.candidate.direction is TrendDirection.UP else "GIẢM"
    windows = {window.minutes: window for window in item.features.windows}
    instant = datetime.fromtimestamp(item.verified_at_ms / 1000, UTC)
    local = instant.astimezone(ZoneInfo(timezone))
    url = f"https://www.binance.com/en/futures/{symbol}"
    text = (
        "<b>XU HƯỚNG NGẮN HẠN ĐƯỢC XÁC NHẬN</b>\n"
        f"<b>{html.escape(symbol)}</b> · {direction} · CONFIRMED\n"
        f"Trend Score: <b>{item.score.score:.1f}</b>\n"
        f"Return 5m/10m/15m: {windows[5].net_log_return * 100:+.2f}% / "
        f"{windows[10].net_log_return * 100:+.2f}% / {windows[15].net_log_return * 100:+.2f}%\n"
        f"Slope strength: {windows[5].slope_strength:.2f} · Efficiency: "
        f"{float(windows[5].directional_efficiency):.2f}\n"
        f"Progressive close: {float(windows[5].progressive_close_ratio):.2f} · "
        f"RVOL/Activity: {_optional(windows[5].rvol)} / "
        f"{_optional(windows[5].activity_ratio)}\n"
        f"Last/Mark: {item.execution.last_price:.8g} / {item.execution.mark_price:.8g} · "
        f"Spread: {item.execution.spread_bps:.2f} bps · Age: {item.execution.age_ms} ms\n"
        f"ICT: {local:%Y-%m-%d %H:%M:%S} · UTC: {instant:%Y-%m-%d %H:%M:%S}\n"
        f'<a href="{url}">Binance Futures</a>\n'
        "Thông tin quan sát thị trường, không phải khuyến nghị giao dịch."
    )
    upper = text.upper()
    if any(term in upper.split() for term in FORBIDDEN_TERMS):
        raise ValueError("directional trading language is forbidden")
    if len(text.encode("utf-16-le")) // 2 > 4096:
        raise ValueError("Telegram message too long")
    return (text,)


def _optional(value: Decimal | None) -> str:
    return "N/A" if value is None else f"{float(value):.2f}"


async def deliver_trend_alert(
    *,
    sender: TelegramSender,
    parts: tuple[str, ...],
    state: TrendStateStore,
    expected: TrendLifecycleState,
    projected: TrendLifecycleState,
    deadline: BatchDeadline,
) -> DeliveryResult:
    result = await sender.send(parts, deadline=deadline)
    commit_trend_delivery(result, state=state, expected=expected, projected=projected)
    return result


def commit_trend_delivery(
    result: DeliveryResult,
    *,
    state: TrendStateStore,
    expected: TrendLifecycleState,
    projected: TrendLifecycleState,
) -> bool:
    """Pure transactional boundary used after send; ambiguous failures never commit."""
    return result.success and state.commit_delivered_confirmation(expected, projected)
