"""Small integration boundary for Binance core bootstrap calls."""

from __future__ import annotations

from .binance_http import BatchDeadline, BinanceHttpClient
from .time_window import BatchWindow, parse_server_time
from .weight import RequestWeightGovernor


async def fetch_batch_window(
    *,
    client: BinanceHttpClient,
    governor: RequestWeightGovernor,
    local_receive_time_ms: int,
    max_clock_skew_ms: int,
    deadline: BatchDeadline,
) -> BatchWindow:
    """Execute B01, anchor weight windows to server time, then derive the batch window."""

    payload = await client.get_json("/fapi/v1/time", documented_weight=1, deadline=deadline)
    server_time_ms = parse_server_time(payload)
    await governor.synchronize_server_time(server_time_ms)
    return BatchWindow.from_server_time(
        server_time_ms=server_time_ms,
        local_receive_time_ms=local_receive_time_ms,
        max_clock_skew_ms=max_clock_skew_ms,
    )
