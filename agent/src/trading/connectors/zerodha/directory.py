"""Exact ticker resolution from Kite's public, exchange-specific instruments CSV."""

import csv
from io import StringIO
import re

import requests

_HEADER = ("instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
           "tick_size,lot_size,instrument_type,segment,exchange").split(",")
_LIMIT = 4 * 1024 * 1024
_TOKEN = re.compile(r"[1-9][0-9]{0,14}")


def _download(venue):
    raw = bytearray()
    with requests.get(f"https://api.kite.trade/instruments/{venue}", stream=True,
                      timeout=15, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Kite directory unavailable. Check connectivity and retry.")
        for chunk in response.iter_content(65536):
            if len(raw) + len(chunk) > _LIMIT:
                raise ValueError("Kite directory exceeds the size limit.")
            raw.extend(chunk)
    if not raw.endswith(b"\n"):
        raise ValueError("Incomplete Kite directory.")
    return raw.decode("utf-8-sig")


def search_instruments(query: str, *, limit: int = 10) -> dict:
    """Read Kite cash listings without a configured account or a private SDK.

    Args:
        query: NSE ticker with .NS or BSE ticker or exchange code with .BO.
        limit: Maximum number of matches. A unique result contains one row.

    Returns:
        Exact listing with separate Kite and exchange tokens, or an empty list.

    Raises:
        ValueError: The directory is missing, malformed or ambiguous.
        requests.RequestException: The download failed.
    """
    symbol = query.strip().upper()
    result = {"status": "ok", "query": symbol, "instruments": []}
    match = re.fullmatch(r"([A-Z0-9][A-Z0-9&_-]{0,39})\.(NS|BO)", symbol)
    if not match or limit < 1:
        return result
    ticker, suffix = match.groups()
    venue = "NSE" if suffix == "NS" else "BSE"
    rows = csv.reader(StringIO(_download(venue)), strict=True)
    if next(rows, None) != _HEADER:
        raise ValueError("Unexpected Kite directory columns.")
    tokens, exchange_tokens = set(), set()
    for row in rows:
        if len(row) != len(_HEADER) or row[-1] != venue or row[-2] not in {venue, "INDICES"}:
            raise ValueError("Invalid Kite directory row or exchange.")
        if row[-2] == "INDICES":
            continue
        token, exchange, native = row[:3]
        if (not _TOKEN.fullmatch(token) or not _TOKEN.fullmatch(exchange) or not native
                or token in tokens or exchange in exchange_tokens):
            raise ValueError("Missing or duplicate Kite identity.")
        tokens.add(token)
        exchange_tokens.add(exchange)
        if native != ticker and not (venue == "BSE" and ticker == exchange):
            continue
        if (result["instruments"] or row[9] != "EQ" or row[5]
                or not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]{0,39}", native)):
            raise ValueError("Ambiguous or unsupported Kite listing.")
        result["instruments"].append({
            "symbol": symbol, "exchange": venue, "instrument_token": token,
            "exchange_token": exchange, "native_symbol": native, "series": row[9], "market": "india_equity",
        })
    if not tokens:
        raise ValueError("Kite directory has no cash listings.")
    return result
