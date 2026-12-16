"""Binance spot quantities and a separate public USD reference for USDT."""

from datetime import datetime, timezone
from decimal import Decimal, DecimalException

import httpx

from src.data_gateway.reads import managed_reader


def spot_pair(symbol: str) -> tuple[str, str]:
    """Validate an exact Binance spot pair for the unified USD checks.

    Args:
        symbol: Uppercase base and quote joined by a slash or hyphen.

    Returns:
        The two asset codes.

    Raises:
        ValueError: A spot leg cannot be identified.
    """
    base, _, quote = symbol.replace("-", "/").partition("/")
    if (not base.isascii() or not base.isalnum() or not quote.isascii() or not quote.isalnum()
            or base == quote or symbol != symbol.upper()):
        raise ValueError("Choose a Binance spot pair such as BTC-USDT.")
    return base, quote


@managed_reader
def usdt_reference() -> tuple[Decimal, str]:
    """Fetch one fixed public USDT/USD reference without sending any account data.

    Returns:
        USD per USDT and the UTC ticker timestamp.

    Raises:
        ValueError: The latest trade is unavailable, stale or invalid.
    """
    try:
        response = httpx.get("https://api.exchange.coinbase.com/products/USDT-USD/ticker",
                             timeout=8, follow_redirects=False)
        response.raise_for_status()
        return _reference(response.json(), datetime.now(timezone.utc))
    except (ValueError, KeyError, TypeError, DecimalException, httpx.HTTPError):
        raise ValueError("Fresh Coinbase USDT/USD reference unavailable. Retry the spot valuation.") from None


def _reference(data, now):
    if not isinstance(data, dict) or not isinstance(data.get("time"), str):
        raise ValueError("Missing ticker timestamp.")
    stamp = datetime.fromisoformat(data["time"].replace("Z", "+00:00"))
    price = Decimal(str(data["price"]))
    if (stamp.tzinfo is None or not 0 <= (now - stamp).total_seconds() <= 300
            or not price.is_finite() or price <= 0):
        raise ValueError("Invalid USDT/USD reference.")
    return price, stamp.astimezone(timezone.utc).isoformat()
