"""UTC-aligned half-open reporting windows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .binance_http import ContractError
from .domain import parse_timestamp_ms

FIVE_MINUTES_MS = 300_000


class ClockSkewError(ValueError):
    """Raised when local and Binance clocks differ beyond the accepted tolerance."""


def parse_server_time(payload: Any) -> int:
    """Validate the public ``/fapi/v1/time`` response contract."""

    if not isinstance(payload, Mapping) or "serverTime" not in payload:
        raise ContractError("time response must contain serverTime")
    try:
        return parse_timestamp_ms(payload["serverTime"], field_name="serverTime")
    except (TypeError, ValueError) as exc:
        raise ContractError("serverTime must be a valid millisecond timestamp") from exc


@dataclass(frozen=True, slots=True)
class BatchWindow:
    window_start_ms: int
    as_of_ms: int
    server_time_ms: int
    local_receive_time_ms: int

    @classmethod
    def from_server_time(
        cls,
        *,
        server_time_ms: int,
        local_receive_time_ms: int,
        max_clock_skew_ms: int,
    ) -> BatchWindow:
        server = parse_timestamp_ms(server_time_ms, field_name="serverTime")
        local = parse_timestamp_ms(local_receive_time_ms, field_name="localReceiveTime")
        if max_clock_skew_ms < 0:
            raise ValueError("max_clock_skew_ms must not be negative")
        if abs(server - local) > max_clock_skew_ms:
            raise ClockSkewError("local clock differs from Binance server time")
        as_of = server // FIVE_MINUTES_MS * FIVE_MINUTES_MS
        return cls(
            window_start_ms=as_of - FIVE_MINUTES_MS,
            as_of_ms=as_of,
            server_time_ms=server,
            local_receive_time_ms=local,
        )

    def contains_candle(self, *, open_time_ms: int, close_time_ms: int) -> bool:
        """Return true for a closed candle within current [start, end)."""

        return (
            self.window_start_ms <= open_time_ms < self.as_of_ms
            and close_time_ms <= self.as_of_ms - 1
        )
