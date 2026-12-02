from __future__ import annotations

from decimal import Decimal

from top_futures_notification_bot.klines import KLINE_COUNT, MINUTE_MS, Candle

AS_OF_MS = 1_796_259_900_000


def raw_series(
    *,
    count: int = KLINE_COUNT,
    price: str = "100",
    quote_volume: str = "100",
    trades: int = 10,
) -> list[list[object]]:
    start = AS_OF_MS - count * MINUTE_MS
    return [
        [
            start + index * MINUTE_MS,
            price,
            price,
            price,
            price,
            "0",
            start + (index + 1) * MINUTE_MS - 1,
            quote_volume,
            trades,
            "0",
            "0",
            "0",
        ]
        for index in range(count)
    ]


def candle_series(
    *, baseline_window_volumes: list[int] | None = None, current_volume: int = 500
) -> tuple[Candle, ...]:
    volumes = baseline_window_volumes or [500] * 12
    candles: list[Candle] = []
    start = AS_OF_MS - KLINE_COUNT * MINUTE_MS
    for index in range(KLINE_COUNT):
        window = index // 5
        volume = volumes[window] / 5 if index < 60 else current_volume / 5
        candles.append(
            Candle(
                open_time_ms=start + index * MINUTE_MS,
                open=Decimal("100"),
                high=Decimal("101") if index >= 60 else Decimal("100"),
                low=Decimal("99") if index >= 60 else Decimal("100"),
                close=Decimal("100"),
                close_time_ms=start + (index + 1) * MINUTE_MS - 1,
                quote_volume=Decimal(str(volume)),
                trade_count=10,
            )
        )
    return tuple(candles)
