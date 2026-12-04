"""Fail-closed parsing for the all-market mini-ticker WebSocket stream."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from .domain import DomainValidationError, ReasonCode, parse_decimal, parse_timestamp_ms

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,30}$")
MAX_FRAME_BYTES = 1_048_576


@dataclass(frozen=True, slots=True)
class RapidPriceObservation:
    symbol: str
    event_time_ms: int
    price: Decimal
    received_monotonic: float

    def __post_init__(self) -> None:
        if not _SYMBOL_RE.fullmatch(self.symbol):
            raise ValueError("invalid canonical symbol")
        if self.price <= 0 or not self.price.is_finite():
            raise ValueError("price must be positive and finite")
        if self.received_monotonic < 0:
            raise ValueError("received monotonic time must be non-negative")


@dataclass(frozen=True, slots=True)
class RapidFrameResult:
    accepted: tuple[RapidPriceObservation, ...]
    rejected: tuple[RapidRecordRejection, ...]


@dataclass(frozen=True, slots=True)
class RapidRecordRejection:
    index: int
    symbol: str | None
    reason: ReasonCode


class RapidFrameError(ValueError):
    def __init__(self, reason: ReasonCode) -> None:
        self.reason = reason
        super().__init__(reason.value)


def parse_rapid_frame(
    frame: str | bytes,
    *,
    universe: frozenset[str],
    received_monotonic: float,
    now_ms: int,
    future_tolerance_ms: int,
) -> RapidFrameResult:
    if isinstance(frame, bytes):
        if len(frame) > MAX_FRAME_BYTES:
            raise RapidFrameError(ReasonCode.RAPID_INVALID_FRAME)
        try:
            text = frame.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise RapidFrameError(ReasonCode.RAPID_INVALID_FRAME) from exc
    else:
        text = frame
        if len(text.encode("utf-8")) > MAX_FRAME_BYTES:
            raise RapidFrameError(ReasonCode.RAPID_INVALID_FRAME)
    try:
        payload: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RapidFrameError(ReasonCode.RAPID_INVALID_FRAME) from exc
    if not isinstance(payload, list):
        raise RapidFrameError(ReasonCode.RAPID_INVALID_FRAME)

    accepted: list[RapidPriceObservation] = []
    rejected: list[RapidRecordRejection] = []
    seen_relevant: set[str] = set()
    for index, raw in enumerate(payload):
        if not isinstance(raw, dict):
            rejected.append(RapidRecordRejection(index, None, ReasonCode.RAPID_INVALID_RECORD))
            continue
        symbol = raw.get("s")
        if not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol):
            rejected.append(RapidRecordRejection(index, None, ReasonCode.RAPID_INVALID_RECORD))
            continue
        if symbol not in universe:
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_UNKNOWN_SYMBOL))
            continue
        if symbol in seen_relevant:
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_INVALID_RECORD))
            continue
        seen_relevant.add(symbol)
        if raw.get("e") != "24hrMiniTicker":
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_INVALID_RECORD))
            continue
        try:
            event_time = parse_timestamp_ms(raw.get("E"), field_name="E")
        except DomainValidationError:
            rejected.append(
                RapidRecordRejection(index, symbol, ReasonCode.RAPID_INVALID_EVENT_TIME)
            )
            continue
        if event_time > now_ms + future_tolerance_ms:
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_FUTURE_EVENT))
            continue
        price_raw = raw.get("c")
        if not isinstance(price_raw, str):
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_INVALID_PRICE))
            continue
        try:
            price = parse_decimal(price_raw, field_name="c")
        except DomainValidationError:
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_INVALID_PRICE))
            continue
        if price <= 0:
            rejected.append(RapidRecordRejection(index, symbol, ReasonCode.RAPID_INVALID_PRICE))
            continue
        accepted.append(RapidPriceObservation(symbol, event_time, price, received_monotonic))
    return RapidFrameResult(tuple(accepted), tuple(rejected))
