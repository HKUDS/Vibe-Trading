"""Exact NSE and BSE lookups against Shoonya's public symbol masters."""

import csv
from io import BytesIO, StringIO
import re
from zipfile import ZipFile

import requests

_HEADER = ["Exchange", "Token", "LotSize", "Symbol", "TradingSymbol", "Instrument", "TickSize", ""]
_ARCHIVE_LIMIT = 2 * 1024 * 1024
_TEXT_LIMIT = 8 * 1024 * 1024


def _download(venue):
    filename = f"{venue}_symbols.txt"
    blob = BytesIO()
    with requests.get(f"https://api.shoonya.com/{filename}.zip", stream=True,
                      timeout=15, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Shoonya directory unavailable. Check connectivity and retry.")
        for chunk in response.iter_content(65536):
            if blob.tell() + len(chunk) > _ARCHIVE_LIMIT:
                raise ValueError("Shoonya archive exceeds the directory size limit.")
            blob.write(chunk)
    with ZipFile(blob) as archive:
        if archive.namelist() != [filename] or archive.getinfo(filename).file_size > _TEXT_LIMIT:
            raise ValueError("Unexpected Shoonya directory archive.")
        with archive.open(filename) as stream:
            raw = stream.read(_TEXT_LIMIT + 1)
    if len(raw) > _TEXT_LIMIT or not raw.endswith(b"\n"):
        raise ValueError("Incomplete or oversized Shoonya directory.")
    return raw.decode("utf-8-sig")


def search_instruments(query: str, *, limit: int = 10) -> dict:
    """Resolve a listed cash-market symbol without loading private settings.

    Args:
        query: Exact NSE EQ ticker (.NS), BSE A/B ticker or BSE code (.BO).
        limit: Maximum result count. A match yields one instrument.

    Returns:
        The requested listing with a venue-specific token and trading symbol.

    Raises:
        ValueError: The directory is malformed or the listing ambiguous.
        requests.RequestException: Download failed.
    """
    symbol = query.strip().upper()
    result = {"status": "ok", "query": symbol, "instruments": []}
    match = re.fullmatch(r"([A-Z0-9][A-Z0-9&_-]{0,39})\.(NS|BO)", symbol)
    if not match or limit < 1:
        return result
    ticker, suffix = match.groups()
    venue = "NSE" if suffix == "NS" else "BSE"
    result["instruments"] = list(resolve_equities(venue, {ticker}).values())
    return result


def resolve_equities(venue: str, tickers: set[str]) -> dict[str, dict]:
    """Resolve a batch from one exchange directory.

    Args:
        venue: NSE or BSE.
        tickers: Bare equity names or BSE exchange codes.

    Returns:
        Unique listings keyed by requested ticker.

    Raises:
        ValueError: Invalid venue or corrupt or ambiguous directory.
        requests.RequestException: Directory download failed.
    """
    if venue not in ("NSE", "BSE"):
        raise ValueError("Unknown Shoonya exchange")
    result = {}
    suffix = "NS" if venue == "NSE" else "BO"
    groups = {"EQ"} if venue == "NSE" else {"A", "B"}
    rows = csv.reader(StringIO(_download(venue)), strict=True)
    if next(rows, None) != _HEADER:
        raise ValueError("Unexpected Shoonya directory columns.")
    tokens = set()
    supported = False
    for row in rows:
        if len(row) != len(_HEADER) or row[0] != venue or row[-1]:
            raise ValueError("Invalid Shoonya directory row or exchange.")
        _, token, _, name, native, group, _, _ = row
        if not re.fullmatch(r"[1-9][0-9]{0,14}", token) or token in tokens:
            raise ValueError("Invalid or duplicate Shoonya instrument token.")
        tokens.add(token)
        if group not in groups:
            continue
        supported = True
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]{0,39}", name) or native != (name + "-EQ" if venue == "NSE" else name):
            raise ValueError("Inconsistent Shoonya trading symbol.")
        candidates = {name, token} if venue == "BSE" else {name}
        for ticker in candidates & tickers:
            if ticker in result:
                raise ValueError("Ambiguous Shoonya listing. Check the exchange and code.")
            result[ticker] = {
                "symbol": f"{ticker}.{suffix}", "exchange": venue, "instrument_token": token,
                "native_symbol": native, "series": group, "market": "india_equity",
            }
    if not supported:
        raise ValueError("Shoonya directory has no supported listings.")
    return result
