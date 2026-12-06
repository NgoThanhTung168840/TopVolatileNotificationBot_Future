"""Network destination and endpoint allowlists."""

from __future__ import annotations

import re
from urllib.parse import urlparse

BINANCE_HOST = "fapi.binance.com"
BINANCE_WS_HOST = "fstream.binance.com"
BINANCE_RAPID_WS_URL = "wss://fstream.binance.com/market/ws/!miniTicker@arr"
TELEGRAM_HOST = "api.telegram.org"
_TELEGRAM_SEND_PATH = re.compile(r"^/bot[0-9]{6,12}:[A-Za-z0-9_-]{20,}/sendMessage$")

ALLOWED_BINANCE_PATHS = frozenset(
    {
        "/fapi/v1/time",
        "/fapi/v1/exchangeInfo",
        "/fapi/v1/ticker/24hr",
        "/fapi/v1/klines",
        "/fapi/v1/ticker/bookTicker",
        "/fapi/v1/premiumIndex",
        "/fapi/v1/fundingInfo",
        "/futures/data/openInterestHist",
    }
)


def is_allowed_binance_url(url: str) -> bool:
    """Return true only for the approved production public market-data routes."""

    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == BINANCE_HOST
        and port in {None, 443}
        and parsed.path in ALLOWED_BINANCE_PATHS
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
        and parsed.username is None
        and parsed.password is None
    )


def is_allowed_telegram_url(url: str) -> bool:
    """Validate the Telegram Bot API host without retaining the token-bearing path."""

    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == TELEGRAM_HOST
        and port in {None, 443}
        and _TELEGRAM_SEND_PATH.fullmatch(parsed.path) is not None
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
        and parsed.username is None
        and parsed.password is None
    )


def is_allowed_rapid_ws_url(url: str) -> bool:
    """Allow only the routed USD-M all-market mini-ticker production stream."""

    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "wss"
        and parsed.hostname == BINANCE_WS_HOST
        and port in {None, 443}
        and parsed.path == "/market/ws/!miniTicker@arr"
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
        and parsed.username is None
        and parsed.password is None
    )
