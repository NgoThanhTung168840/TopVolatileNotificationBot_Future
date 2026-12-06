"""Neutral, HTML-safe Telegram presentation with UTF-16-safe block splitting."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .logging_utils import redact_text
from .scoring import ScoredCandidate
from .selection import MarketContext
from .state import ProjectedRank

TELEGRAM_LIMIT = 4096
_SYMBOL = re.compile(r"^[A-Z0-9]{2,20}$")


@dataclass(frozen=True, slots=True)
class Report:
    as_of: datetime
    universe_count: int
    eligible_count: int
    candidates: tuple[ScoredCandidate, ...]
    states: tuple[ProjectedRank, ...]
    context: MarketContext


@dataclass(frozen=True, slots=True, repr=False)
class AlertRedactionContext:
    bot_token: str
    main_chat_id: str
    admin_chat_id: str | None = None

    def __post_init__(self) -> None:
        if not self.bot_token.strip() or not self.main_chat_id.strip():
            raise ValueError("alert redaction requires bot token and main chat id")
        if self.admin_chat_id is not None and not self.admin_chat_id.strip():
            raise ValueError("configured admin chat id must not be blank")

    @property
    def secrets(self) -> tuple[str, ...]:
        return (
            (self.bot_token, self.main_chat_id)
            if self.admin_chat_id is None
            else (self.bot_token, self.main_chat_id, self.admin_chat_id)
        )

    def __repr__(self) -> str:
        return "AlertRedactionContext(<redacted>)"


def utf16_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _d(value: Decimal, places: int = 2, *, sign: bool = False) -> str:
    rendered = f"{value:.{places}f}"
    return f"+{rendered}" if sign and value > 0 else rendered


def _header(report: Report) -> str:
    if not 1 <= len(report.candidates) <= 3 or len(report.candidates) != len(report.states):
        raise ValueError("normal report requires matching one to three candidates and states")
    as_of_text = html.escape(report.as_of.strftime("%Y-%m-%d %H:%M %Z"))
    return (
        f"<b>📊 TOP ALTCOIN FUTURES</b> · {as_of_text}\n"
        f"Universe {report.universe_count} · Eligible {report.eligible_count}\n"
        "Quan sát dữ liệu, không phải khuyến nghị giao dịch."
    )


def _candidate(candidate: ScoredCandidate, state: ProjectedRank, as_of: datetime) -> str:
    symbol = candidate.symbol
    if state.symbol != symbol or not _SYMBOL.fullmatch(symbol):
        raise ValueError("candidate symbol/state mismatch or invalid symbol")
    p, m = candidate.preliminary, candidate.preliminary.metrics
    next_funding = (
        "N/A"
        if candidate.premium.next_funding_time_ms <= 0
        else datetime.fromtimestamp(
            candidate.premium.next_funding_time_ms / 1000,
            tz=as_of.tzinfo,
        ).strftime("%H:%M")
    )
    safe_symbol = html.escape(symbol, quote=True)
    direction_icon = "🟢" if m.return_5m >= 0 else "🔴"
    return (
        f"<b>#{state.rank} {safe_symbol}</b> {direction_icon} · "
        f"Score {_d(candidate.opportunity_score)} "
        f"· {state.movement.value} x{state.streak}\n"
        f"Swing 1/5/15m {_d(m.swing_1m)}% / {_d(m.swing_5m)}% / {_d(m.swing_15m)}% "
        f"· Ret 5m {_d(m.return_5m, sign=True)}%\n"
        f"RVOL {_d(m.rvol)}x · Activity {_d(m.activity_ratio)}x · "
        f"OI {_d(candidate.open_interest.change_percent, sign=True)}%\n"
        f"Funding {_d(candidate.premium.funding_rate_percent, 4, sign=True)}% / "
        f"{candidate.premium.funding_interval_hours}h · Next {next_funding} · "
        f"Spread {_d(p.book.spread_bps)} bps\n"
        f"Price {_d(m.last_price, 8)} · "
        f'<a href="https://www.binance.com/en/futures/{safe_symbol}">Binance Futures</a>'
    )


def split_html_blocks(blocks: tuple[str, ...], *, limit: int = TELEGRAM_LIMIT) -> tuple[str, ...]:
    if not blocks or limit <= 0:
        raise ValueError("split requires blocks and a positive limit")
    reserve = utf16_units("<b>Part 999/999</b>\n")
    if any(utf16_units(block) + reserve > limit for block in blocks):
        raise ValueError("an atomic HTML block exceeds Telegram capacity")
    groups: list[list[str]] = []
    for block in blocks:
        proposed = "\n\n".join((*groups[-1], block)) if groups else block
        if groups and utf16_units(proposed) + reserve <= limit:
            groups[-1].append(block)
        else:
            groups.append([block])
    if len(groups) == 1:
        return ("\n\n".join(groups[0]),)
    total = len(groups)
    parts = tuple(
        f"<b>Part {index}/{total}</b>\n" + "\n\n".join(group)
        for index, group in enumerate(groups, 1)
    )
    if any(utf16_units(part) > limit for part in parts):
        raise ValueError("Telegram part exceeds capacity")
    return parts


def render_report(report: Report) -> tuple[str, ...]:
    blocks = [_header(report)]
    blocks.extend(
        _candidate(candidate, state, report.as_of)
        for candidate, state in zip(report.candidates, report.states, strict=True)
    )
    return split_html_blocks(tuple(blocks))


def render_heartbeat(
    *, as_of: datetime, universe_count: int, eligible_count: int
) -> tuple[str, ...]:
    as_of_text = html.escape(as_of.strftime("%Y-%m-%d %H:%M %Z"))
    return (
        f"<b>ALTCOIN FUTURES heartbeat</b> | as_of {as_of_text}\n"
        "Batch thành công; không có ứng viên đủ tiêu chuẩn.\n"
        f"Universe: {universe_count} | Eligible: {eligible_count}\n"
        "Quan sát dữ liệu, không phải khuyến nghị giao dịch.",
    )


def _escaped_text_blocks(value: str, *, capacity: int) -> tuple[str, ...]:
    blocks: list[str] = []
    current = ""
    for character in value:
        escaped = html.escape(character)
        if current and utf16_units(current + escaped) > capacity:
            blocks.append(current)
            current = escaped
        else:
            current += escaped
    if current:
        blocks.append(current)
    return tuple(blocks) or ("(no detail)",)


def render_admin_alert(
    *,
    code: str,
    detail: str,
    redaction: AlertRedactionContext,
    partial_parts: int = 0,
) -> tuple[str, ...]:
    safe_code = redact_text(code, redaction.secrets)
    safe_detail = redact_text(detail, redaction.secrets)
    header = "<b>Technical alert</b>"
    footer = f"Partial delivery: {partial_parts} part(s)"
    capacity = TELEGRAM_LIMIT - utf16_units("<b>Part 999/999</b>\n")
    code_blocks = _escaped_text_blocks(f"Code: {safe_code}", capacity=capacity)
    detail_blocks = _escaped_text_blocks(f"Detail: {safe_detail}", capacity=capacity)
    return split_html_blocks((header, *code_blocks, *detail_blocks, footer))
