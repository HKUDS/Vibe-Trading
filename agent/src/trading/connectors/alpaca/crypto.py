"""Unauthenticated Alpaca US crypto market data, independent of stock and order clients."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from time import sleep

import httpx

from src.trading.crypto_reads import valid_bars, valid_price

_ROOT = "https://data.alpaca.markets/v1beta3/crypto/us/"
# Bound the extra latency of one public GET. Never return a future quote.
_MAX_RECHECK_LEAD = timedelta(milliseconds=100)
_INVALID = "Invalid Alpaca crypto response. Check the USD pair and retry."


def _read(pair, endpoint, **params):
    if not re.fullmatch(r"[A-Z0-9]{2,12}/USD", pair):
        raise ValueError("Specify a single Alpaca crypto pair such as BTC/USD.")
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=10) as client:
            response = client.get(_ROOT + endpoint, params={"symbols": pair, **params})
        if response.status_code != 200:
            raise RuntimeError("Alpaca public crypto read failed. Check the pair or retry later.")
        body = response.json()
    except (httpx.HTTPError, ValueError):
        raise RuntimeError(_INVALID) from None
    key = endpoint.split("/")[-1]
    if (not isinstance(body, dict) or body.get("status", "ok") != "ok"
            or any(body.get(k) for k in ("error", "errors", "code", "partial", "truncated"))
            or not isinstance(body.get(key), dict) or set(body[key]) != {pair}):
        raise RuntimeError(_INVALID)
    return body[key][pair]


def _timestamp(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z", raw):
        raise RuntimeError(_INVALID)
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        raise RuntimeError(_INVALID) from None
    # fromisoformat truncates nanoseconds. Round up for the future-time
    # check and preserve the original string in the response.
    fraction = raw[:-1].partition(".")[2]
    if any(d != "0" for d in fraction[6:]):
        try:
            stamp += timedelta(microseconds=1)
        except OverflowError:
            raise RuntimeError(_INVALID) from None
    return stamp


def _quote(pair):
    for attempt in range(2):
        row = _read(pair, "latest/quotes")
        if (not isinstance(row, dict) or not all(valid_price(row.get(k)) for k in ("bp", "ap", "bs", "as"))
                or Decimal(str(row["bp"])) > Decimal(str(row["ap"]))):
            raise RuntimeError(_INVALID)
        lead = _timestamp(row.get("t")) - datetime.now(timezone.utc)
        if -timedelta(days=1) < lead <= timedelta(0):
            break
        if lead < timedelta(0):
            raise RuntimeError("Invalid Alpaca crypto quote: stale timestamp. Check the pair and retry.")
        if attempt or lead > _MAX_RECHECK_LEAD:
            raise RuntimeError("Invalid Alpaca crypto quote: future timestamp. Check the system clock and retry.")
        sleep(lead.total_seconds())
    return {
        "status": "ok", "symbol": pair, "market": "crypto", "source": "alpaca_crypto_us",
        "quote": {"bid": row["bp"], "ask": row["ap"], "bid_size": row["bs"], "ask_size": row["as"], "time": row["t"]},
    }


def _openings(now, period, limit):
    """Latest first, with UTC Mondays and actual calendar months."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "1M":
        month = now.year * 12 + now.month - 1
        return [midnight.replace(year=(month - i) // 12, month=(month - i) % 12 + 1, day=1) for i in range(limit)]
    if period in ("1w", "1W"):
        latest = midnight - timedelta(days=now.weekday())
        step = timedelta(weeks=1)
    else:
        minutes = int(period[:-1]) * {"m": 1, "h": 60, "d": 1440}[period[-1].lower()]
        step = timedelta(minutes=minutes)
        latest = midnight + ((now - midnight) // step) * step
    return [latest - i * step for i in range(limit)]


def _history(pair, period, limit, timeframe):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("For Alpaca crypto use a limit from 1 to 1000.")
    period = period.strip()
    # Preserve the original daily contract. Intraday, weekly and monthly
    # requests end before the forming bar, whose publication time varies.
    closed = timeframe != "1Day"
    openings = _openings(datetime.now(timezone.utc), period, limit + int(closed))
    params = {}
    if closed:
        params["end"] = (openings.pop(0) - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = _read(pair, "bars", timeframe=timeframe, limit=limit, sort="desc",
                 start=openings[-1].date().isoformat(), **params)
    if not isinstance(rows, list) or len(rows) != limit:
        raise RuntimeError("Incomplete Alpaca crypto history. Retry or request fewer bars.")
    bars = []
    for row, opening in zip(reversed(rows), reversed(openings), strict=True):
        if not isinstance(row, dict) or row.get("t") != opening.strftime("%Y-%m-%dT%H:%M:%SZ"):
            raise RuntimeError(_INVALID)
        bars.append({"time": str(int(opening.timestamp()) * 1000),
                     "open": row.get("o"), "high": row.get("h"), "low": row.get("l"),
                     "close": row.get("c"), "volume": row.get("v")})
    if not valid_bars(bars, period=period):
        raise RuntimeError(_INVALID)
    return {"status": "ok", "symbol": pair, "market": "crypto", "source": "alpaca_crypto_us",
            "period": period, "closed_only": closed, "requested_limit": limit, "returned_count": len(bars), "bars": bars}
