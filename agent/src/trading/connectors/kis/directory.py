"""Exact KRX stock identities from KIS's public fixed-width masters."""

from io import BytesIO
import re
from zipfile import ZipFile

import requests

# KIS stocks_info/kis_{kospi,kosdaq}_code_mst.py. Offsets count bytes,
# including the 40-byte CP949 name, excluding the line ending.
_MARKETS = {"KS": ("KOSPI", 288), "KQ": ("KOSDAQ", 282)}
_ARCHIVE_LIMIT = 2 * 1024 * 1024
_TEXT_LIMIT = 8 * 1024 * 1024


def _download(venue):
    filename = f"{venue.lower()}_code.mst"
    url = f"https://new.real.download.dws.co.kr/common/master/{filename}.zip"
    data = BytesIO()
    with requests.Session() as client:
        client.trust_env = False  # Never send ambient netrc credentials.
        with client.get(url, stream=True, timeout=15, allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError("KIS directory unavailable. Check connectivity and retry.")
            for chunk in response.iter_content(65536):
                if data.tell() + len(chunk) > _ARCHIVE_LIMIT:
                    raise ValueError("Oversized KIS directory archive.")
                data.write(chunk)
    with ZipFile(data) as archive:
        if archive.namelist() != [filename] or archive.getinfo(filename).file_size > _TEXT_LIMIT:
            raise ValueError("Unexpected KIS directory archive.")
        with archive.open(filename) as stream:
            raw = stream.read(_TEXT_LIMIT + 1)
    if len(raw) > _TEXT_LIMIT or not raw.endswith(b"\n"):
        raise ValueError("Incomplete KIS directory.")
    return raw


def search_instruments(query: str, *, limit: int = 10) -> dict:
    """Look up a six-digit stock in exactly one public KIS directory.

    Args:
        query: KOSPI (.KS) or KOSDAQ (.KQ) listing with leading zeros.
        limit: Maximum result count. At most one entry can match.

    Returns:
        The exchange, native code, name and ISIN, or an empty exact match.

    Raises:
        ValueError: Invalid directory format, identity or duplicate listing.
        requests.RequestException: Public download failed.
    """
    from src.portfolio.extraetf import isin_checksum_ok

    symbol = query.strip().upper()
    result = {"status": "ok", "query": symbol, "instruments": []}
    match = re.fullmatch(r"([0-9]{6})\.(KS|KQ)", symbol)
    if not match or limit < 1:
        return result
    ticker, suffix = match.groups()
    venue, width = _MARKETS[suffix]
    codes, identifiers = set(), set()
    for row in _download(venue).splitlines():
        if len(row) != width:
            raise ValueError("Unexpected KIS master record length.")
        if row[61:63] != b"ST" or not re.fullmatch(rb"[0-9]{6}   ", row[:9]):
            continue
        code = row[:6].decode("ascii")
        isin = row[9:21].decode("ascii")
        name = row[21:61].decode("cp949").strip()
        if (code in codes or isin in identifiers or not name or not name.isprintable()
                or not re.fullmatch(r"KR[0-9A-Z]{9}[0-9]", isin) or not isin_checksum_ok(isin)):
            raise ValueError("Invalid or duplicate KIS listing.")
        identifiers.add(isin)
        codes.add(code)
        if code == ticker:
            result["instruments"].append(dict(symbol=symbol, native_symbol=code, exchange=venue,
                                              isin=isin, name=name, market="kr_equity", currency="KRW"))
    if not codes:
        raise ValueError("No supported KIS stocks in the directory.")
    return result
