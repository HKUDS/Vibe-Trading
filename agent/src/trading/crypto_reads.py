"""Validation for public crypto spot prices and volume bars."""

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import math
import time

from src.utils.json_values import finite_float


def valid_ticker_time(value: object) -> bool:
    """Require an observed ticker within the same window as the public check.

    Args:
        value: Exchange timestamp in Unix milliseconds as an integer or text.

    Returns:
        Whether the ticker is less than a day old and not ahead of this clock.
        Order gates independently enforce their shorter exposure window.
    """
    if not isinstance(value, (str, int)):
        return False
    stamp = str(value)
    return (len(stamp) == 13 and stamp.isascii() and stamp.isdigit()
            and 0 <= time.time_ns() // 1_000_000 - int(stamp) < 86_400_000)


def positive_number(value: object) -> float | None:
    """Parse a positive spot price or order size, excluding boolean flags.

    Args:
        value: Raw price, quantity or notional.

    Returns:
        A finite positive number, or None for invalid input.
    """
    number = None if isinstance(value, bool) else finite_float(value)
    return number if number is not None and number > 0 else None


def valid_price(value) -> bool:
    """Check for a finite, positive price.

    Args:
        value: Numeric price or its decimal string.

    Returns:
        Whether the value represents a usable price.
    """
    return positive_number(value) is not None


def _volume(value):
    return (not isinstance(value, bool) and math.isfinite(float(value))
            and Decimal(str(value)) >= 0)


def valid_spot_quote(quote) -> bool:
    """Check supplied spot fields without implying a missing book or range.

    Args:
        quote: Normalized ticker with a last price or both sides of the book.

    Returns:
        False for a crossed book, impossible range or invalid supplied amounts.
    """
    try:
        values = {}
        for name in ("last", "bid", "ask", "bid_size", "ask_size", "open", "open_24h",
                     "low", "high", "low_24h", "high_24h", "prev_close"):
            value = quote.get(name)
            if value is not None:
                if not valid_price(value):
                    return False
                values[name] = Decimal(str(value))
        if "last" not in values and not {"bid", "ask"} <= values.keys():
            return False
        if "bid" in values and "ask" in values and values["bid"] > values["ask"]:
            return False
        for suffix in ("", "_24h"):
            low, high = values.get("low" + suffix), values.get("high" + suffix)
            if low is not None and high is not None and low > high:
                return False
            for price in (values.get("last"), values.get("open" + suffix)):
                if price is not None and ((low is not None and price < low) or (high is not None and price > high)):
                    return False
        return all(_volume(quote[k]) for k in ("volume", "volume_24h") if quote.get(k) is not None)
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return False


def _aligned(stamp: datetime, period: str) -> bool:
    # Check individual opens so thin markets can skip empty intervals.
    if stamp.second or stamp.microsecond:
        return False
    minutes = stamp.hour * 60 + stamp.minute
    if period.endswith("m"):
        unit = int(period[:-1])
        return unit > 0 and minutes % unit == 0
    if period.endswith(("h", "H")):
        unit = int(period[:-1]) * 60
        return unit > 0 and minutes % unit == 0
    if minutes:
        return False
    if period in ("1w", "1W"):
        return stamp.weekday() == 0
    if period == "1M":
        return stamp.day == 1
    return period in ("1d", "1D")


def valid_bars(bars, *, period: str, utc_strings=False, offset_hours=0) -> bool:
    """Validate OHLCV values and strictly increasing bar times.

    Args:
        bars: Shaped exchange rows in chronological order.
        period: Validated connector timeframe, preserving minute/month case.
        offset_hours: Venue session offset from UTC for millisecond timestamps.
        utc_strings: Parse Upbit UTC times instead of integer milliseconds.

    Returns:
        Whether the batch is nonempty, chronological and internally consistent.
    """
    previous = None
    try:
        for row in bars:
            stamp = row["time"]
            if utc_strings:
                current = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S")
                if current.isoformat() != stamp:
                    return False
            else:
                if not stamp.isascii() or not stamp.isdigit() or len(stamp) > 16 or int(stamp) <= 0:
                    return False
                current = datetime(1970, 1, 1) + timedelta(milliseconds=int(stamp), hours=offset_hours)
            if not _aligned(current, period):
                return False
            if previous is not None and current <= previous:
                return False
            previous = current
            if not all(valid_price(row[key]) for key in ("open", "high", "low", "close")):
                return False
            low, high = Decimal(str(row["low"])), Decimal(str(row["high"]))
            if not all(low <= Decimal(str(row[key])) <= high for key in ("open", "close")):
                return False
            if not _volume(row["volume"]):
                return False
    except (KeyError, AttributeError, ValueError, TypeError, OverflowError, InvalidOperation):
        return False
    return previous is not None
