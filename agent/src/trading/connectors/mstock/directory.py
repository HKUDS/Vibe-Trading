"""Cash listings from the public Mirae Asset Type B instrument master."""

from collections import Counter
from hashlib import sha256
import json
import re
import threading
import time

import httpx

from src.data_gateway.reads import current_gateway

_URL = "https://api.miraeassetmaps.in/openapi/typeb/instruments/OpenAPIScripMaster"
_MAX_BYTES = 48 * 1024 * 1024
_SPACE = re.compile(r"[ \r\n\t]*")


def _download():
    raw = bytearray()
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=25) as client:
        with client.stream("GET", _URL, headers={"Accept": "application/json"}) as response:
            if response.status_code != 200:
                raise ValueError("mStock directory unavailable. Retry the public lookup.")
            for chunk in response.iter_bytes(65536):
                if len(raw) + len(chunk) > _MAX_BYTES:
                    raise ValueError("mStock directory exceeds the size limit.")
                raw.extend(chunk)
    return raw.decode("utf-8-sig").strip()


def _records(text):
    # Decode one contract at a time. Most of this large array is derivatives.
    if not text.startswith("[") or not text.endswith("]"):
        raise ValueError("Incomplete mStock directory.")
    decoder = json.JSONDecoder()
    offset = 1
    while True:
        row, end = decoder.raw_decode(text, _SPACE.match(text, offset).end())
        if not isinstance(row, dict) or not isinstance(row.get("exch_seg"), str):
            raise ValueError("Invalid mStock instrument.")
        yield row
        end = _SPACE.match(text, end).end()
        if end == len(text) - 1:
            return
        if text[end] != ",":
            raise ValueError("Invalid mStock directory separator.")
        offset = end + 1


_refresh = threading.Lock()
_SERIES = {"NSE": {"EQ"}, "BSE": {"A", "B"}}


def _index():
    # Retain conflicts, including non-equity symbols sharing an equity token.
    index = {venue: [] for venue in _SERIES}
    for row in _records(_download()):
        venue = row["exch_seg"]
        if venue not in index:
            continue
        token, native = row.get("token"), row.get("symbol")
        if not isinstance(token, str) or not isinstance(native, str):
            raise ValueError("Missing mStock identity.")
        series = None
        if (row.get("instrumenttype") == ("EQ" if venue == "NSE" else "Equity")
                and row.get("expiry") == "" and row.get("strike") == ""):
            series = next((group for group in _SERIES[venue] if row.get("name") == f"{native}-{group}"), None)
        index[venue].append([token, native, series])
    return index


def _checksum(index):
    return sha256(json.dumps(index, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _fresh(gateway, key):
    cached = gateway.cache.get(key)
    if cached and 0 <= time.time() - cached["stored_at"] <= gateway.config.ttl:
        entry = cached.get("payload")
        if isinstance(entry, dict) and entry.get("sha256") == _checksum(entry.get("index")):
            return entry["index"]
    return None


def _directory():
    gateway = current_gateway.get()
    if gateway is None:
        return _index()
    key = gateway._key("mstock:cash-directory:v1", {"url": _URL})
    cached = _fresh(gateway, key)
    if cached is not None:
        return cached
    # A timed-out download still occupies its original gateway slot. Never
    # launch a second copy while that worker finishes validating the file.
    if not _refresh.acquire(blocking=False):
        raise ValueError("mStock refresh in progress. Retry shortly.")
    try:
        cached = _fresh(gateway, key)
        if cached is not None:
            return cached
        index = _index()
        if all(index.values()):
            try:
                gateway.cache.put(key, {"index": index, "sha256": _checksum(index)})
            except OSError:
                pass
        return index
    finally:
        _refresh.release()


def search_instruments(query: str, *, limit: int = 10) -> dict:
    """Look up one cash listing without using a session or a configured account.

    Args:
        query: NSE ticker with .NS or BSE ticker or numeric code with .BO.
        limit: Maximum results. Only a unique listing may be returned.

    Returns:
        The exact public listing or an empty result.

    Raises:
        ValueError: The directory is malformed, ambiguous or unavailable.
        httpx.HTTPError: The public download failed.
    """
    symbol = query.strip().upper()
    result = {"status": "ok", "query": symbol, "instruments": []}
    match = re.fullmatch(r"([A-Z0-9][A-Z0-9&_-]{0,39})\.(NS|BO)", symbol)
    if not match or limit < 1:
        return result
    ticker, suffix = match.groups()
    venue = "NSE" if suffix == "NS" else "BSE"
    tokens = Counter()
    for token, native, series in _directory()[venue]:
        tokens[token] += 1
        if native != ticker and not (venue == "BSE" and ticker == token):
            continue
        if (result["instruments"] or not re.fullmatch(r"[1-9][0-9]{0,14}", token)
                or not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]{0,39}", native)
                or series not in _SERIES[venue]):
            raise ValueError("Ambiguous or unsupported mStock listing.")
        result["instruments"].append({
            "symbol": symbol, "native_symbol": native, "exchange": venue, "market": "india_equity",
            "series": series, "instrument_token": token,
        })
    if result["instruments"] and tokens[result["instruments"][0]["instrument_token"]] != 1:
        raise ValueError("Ambiguous mStock token.")
    if not tokens:
        raise ValueError("Missing mStock exchange.")
    return result
