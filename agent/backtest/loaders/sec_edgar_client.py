"""Shared SEC EDGAR REST client: ticker->CIK mapping + filings/facts fetch.

The U.S. SEC publishes free, no-auth JSON endpoints for company filings and
XBRL financial facts. Three public facts drive this module:

* ``https://www.sec.gov/files/company_tickers.json`` maps every reporting
  ticker to its numeric CIK (Central Index Key).
* ``https://data.sec.gov/submissions/CIK##########.json`` returns a company's
  recent filing index, keyed by the **zero-padded 10-digit** CIK.
* ``https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`` returns the
  full set of reported XBRL financial concepts for that same padded CIK.

SEC rate-limits by source IP and asks every client to send a descriptive
``User-Agent`` carrying a contact address; bursting without one earns a
temporary block. Every request therefore routes through the shared
:mod:`backtest.loaders._http` throttle under the ``"sec"`` host bucket, and the
UA defaults to a Vibe-Trading contact string overridable via
``VIBE_TRADING_SEC_UA``.

This module is a thin transport client, not a :class:`DataLoaderProtocol`
implementation: it returns raw decoded JSON for downstream loaders/tools to
shape. The ticker->CIK table is fetched once per process and memoized.
"""

from __future__ import annotations

import logging
import json
from copy import deepcopy
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, Optional

from backtest.loaders._http import (
    DEFAULT_USER_AGENT,
    resolve_min_interval,
    throttled_get,
    throttled_get_json,
)
from backtest.loaders.acquisition import source_deadline

logger = logging.getLogger(__name__)

_HOST_KEY = "sec"
# SEC asks for no more than ~10 requests/second; 0.12s spacing keeps us well
# under that even with jitter, and is the floor mandated by the parcel contract.
_MIN_INTERVAL_DEFAULT = 0.12
_MIN_INTERVAL_ENV = "VIBE_TRADING_SEC_MIN_INTERVAL"

_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

# Symbol suffixes that denote a market rather than a share class, so they can be
# stripped before a ticker lookup.
_MARKET_SUFFIXES = frozenset({"US"})
_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
_ARCHIVE_HTML = re.compile(
    r"https://www\.sec\.gov/Archives/edgar/data/[0-9]+/[0-9]{18}/"
    r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,249}\.(?i:html?)"
)
_MAX_DOCUMENT_BYTES = 12 * 1024 * 1024

_UA_ENV = "VIBE_TRADING_SEC_UA"
# SEC's fair-access policy wants a real contact in the UA. Override via env to
# present your own address; this default keeps the client compliant out of box.
_DEFAULT_SEC_UA = f"Vibe-Trading/1.0 (contact: vibe-trading@example.com) {DEFAULT_USER_AGENT}"

# Process-wide memoized ticker->CIK map ("AAPL" -> "0000320193"), built lazily.
_TICKER_CACHE: Optional[Dict[str, str]] = None
_TICKER_CACHE_LOCK = threading.Lock()


def _min_interval() -> float:
    """Resolve the effective per-request spacing, never below the 0.12s floor."""
    return max(_MIN_INTERVAL_DEFAULT, resolve_min_interval(_MIN_INTERVAL_ENV, _MIN_INTERVAL_DEFAULT))


def _user_agent() -> str:
    """Return the compliant contact UA, honoring the ``VIBE_TRADING_SEC_UA`` override."""
    from src.config.accessor import get_env_config

    override = get_env_config().data.vibe_trading_sec_ua
    if override and override.strip():
        return override.strip()
    return _DEFAULT_SEC_UA


def _sec_get_json(url: str) -> Any:
    """GET ``url`` as JSON through the shared SEC-bucket throttle.

    Args:
        url: Fully-qualified SEC endpoint URL.

    Returns:
        The decoded JSON body (typically a ``dict``).

    Raises:
        requests.RequestException: On a non-2xx status or undecodable body,
            propagated unchanged for the caller to classify.
    """
    return throttled_get_json(
        url,
        host_key=_HOST_KEY,
        min_interval=_min_interval(),
        headers={"User-Agent": _user_agent(), "Accept": "application/json"},
    )


def get_primary_document(url: str) -> str:
    """Read one HTML primary document from the official EDGAR Archives.

    Args:
        url: Primary-document URL resolved from an issuer's submissions index.

    Returns:
        Decoded HTML, including visible inline XBRL markup.

    Raises:
        ValueError: The document location, format or size is unsupported.
        requests.RequestException: The SEC request failed.
        TimeoutError: The shared source deadline expired while reading the body.
    """
    if not _ARCHIVE_HTML.fullmatch(url):
        raise ValueError(
            "Expected an HTML primary document in the official SEC Archives"
        )
    return _read_document(url)


def get_ownership_document(url: str) -> tuple[str, str]:
    """Fetch the XML behind an indexed Form 4 presentation link.

    Args:
        url: Official SEC Archives XML or ownership stylesheet URL from submissions.

    Returns:
        Raw XML URL and UTF-8 document bytes decoded as text.

    Raises:
        ValueError: The location, format, size or redirect is unsupported.
    """
    match = re.fullmatch(
        r"(https://www\.sec\.gov/Archives/edgar/data/[0-9]+/[0-9]{18}/)"
        r"(?:xslF345X[0-9]+/)?([a-zA-Z0-9][a-zA-Z0-9._-]{0,249}\.(?i:xml))",
        url,
    )
    if not match:
        raise ValueError("Expected an ownership XML document in the official SEC Archives")
    raw = match[1] + match[2]
    return raw, _read_document(raw, ownership=True)


def _read_document(url: str, *, ownership: bool = False) -> str:
    types = ("application/xml", "text/xml") if ownership else ("text/html", "application/xhtml+xml")
    with throttled_get(
        url,
        host_key=_HOST_KEY,
        min_interval=_min_interval(),
        headers={
            "User-Agent": _user_agent(),
            "Accept": ", ".join(types),
        },
        allow_redirects=False,
        stream=True,
    ) as response:
        if 300 <= response.status_code < 400:
            raise ValueError(
                "The SEC Archives returned a redirect for the primary document"
            )
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").lower()
        if content_type.split(";", 1)[0].strip() not in types:
            raise ValueError("The SEC primary document did not return " + ("XML" if ownership else "HTML"))
        body = bytearray()
        deadline = source_deadline.get()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("SEC primary document exceeded the request deadline")
            if ownership and len(body) + len(chunk) > 2 * 1024 * 1024:
                raise ValueError("SEC ownership XML exceeds 2 MiB")
            if len(body) + len(chunk) > _MAX_DOCUMENT_BYTES:
                raise ValueError(
                    "SEC primary document exceeds the 12 MiB download limit"
                )
            body.extend(chunk)
        if ownership:
            return body.decode("utf-8-sig")
        if "charset=" in content_type and response.encoding:
            return body.decode(response.encoding)
        try:
            return body.decode("utf-8-sig")
        except UnicodeDecodeError:
            return body.decode("windows-1252")


def _pad_cik(cik: str | int) -> str:
    """Normalize a CIK to the SEC's zero-padded 10-digit string form.

    Args:
        cik: A CIK as an int or a string that may already be padded or carry a
            leading ``"CIK"`` prefix.

    Returns:
        The CIK as exactly 10 digits, e.g. ``"0000320193"``.

    Raises:
        ValueError: If ``cik`` contains no digits.
    """
    digits = "".join(ch for ch in str(cik) if ch.isdigit())
    if not digits:
        raise ValueError(f"CIK has no digits: {cik!r}")
    return digits.zfill(10)


def _build_ticker_map(payload: Any) -> Dict[str, str]:
    """Build an uppercase ticker->padded-CIK map from the tickers payload.

    The SEC payload is a dict of positional string keys to records shaped like
    ``{"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}``. A
    malformed row is skipped rather than aborting the whole map.

    Args:
        payload: Decoded ``company_tickers.json`` body.

    Returns:
        Mapping of upper-cased ticker to zero-padded 10-digit CIK.
    """
    records = payload.values() if isinstance(payload, dict) else payload
    mapping: Dict[str, str] = {}
    for record in records or []:
        if not isinstance(record, dict):
            continue
        ticker = record.get("ticker")
        cik = record.get("cik_str", record.get("cik"))
        if not ticker or cik is None:
            continue
        try:
            mapping[str(ticker).strip().upper()] = _pad_cik(cik)
        except ValueError:
            logger.debug("skipping ticker row with bad CIK: %r", record)
    return mapping


def _ticker_map() -> Dict[str, str]:
    """Return the process-wide ticker->CIK map, fetching once and memoizing.

    Returns:
        Mapping of upper-cased ticker to zero-padded 10-digit CIK.

    Raises:
        requests.RequestException: If the one-time tickers fetch fails.
    """
    global _TICKER_CACHE
    if _TICKER_CACHE is not None:
        return _TICKER_CACHE
    with _TICKER_CACHE_LOCK:
        if _TICKER_CACHE is None:
            payload = _sec_get_json(_TICKERS_URL)
            _TICKER_CACHE = _build_ticker_map(payload)
    return _TICKER_CACHE


def cik_for(ticker: str) -> Optional[str]:
    """Resolve a ticker symbol to its zero-padded 10-digit CIK.

    Args:
        ticker: A U.S. equity ticker (case-insensitive), e.g. ``"AAPL"``.

    Returns:
        The padded CIK string (``"0000320193"``) or ``None`` when the ticker is
        empty or absent from the SEC table.

    Raises:
        requests.RequestException: If the one-time tickers fetch fails.
    """
    if not ticker or not ticker.strip():
        return None
    table = _ticker_map()
    candidate = ticker.strip().upper()
    if candidate in table:
        return table[candidate]
    # ``AAPL.US`` is this project's US symbol convention while the SEC table
    # carries the bare ticker. Only a known market suffix may be stripped — a
    # trailing ``.B`` is a share class, not a market.
    head, _, tail = candidate.rpartition(".")
    if head and tail in _MARKET_SUFFIXES:
        candidate = head
        if candidate in table:
            return table[candidate]
    # The SEC table writes share classes with a dash (``BRK-B``, ``MOG-A``) and
    # contains no dots at all; users and vendors commonly write a dot.
    return table.get(candidate.replace(".", "-"))


def get_submissions(cik: str | int) -> Dict[str, Any]:
    """Fetch the filing-index ("submissions") JSON for a CIK.

    Args:
        cik: A CIK as int or string; padded to 10 digits internally.

    Returns:
        The decoded submissions document (company metadata + recent filings).

    Raises:
        ValueError: If ``cik`` contains no digits.
        requests.RequestException: On a non-2xx status or undecodable body.
    """
    return _sec_get_json(_SUBMISSIONS_URL.format(cik=_pad_cik(cik)))


def get_company_facts(cik: str | int) -> Dict[str, Any]:
    """Fetch the XBRL ``companyfacts`` JSON for a CIK.

    Args:
        cik: A CIK as int or string; padded to 10 digits internally.

    Returns:
        The decoded company-facts document (all reported XBRL concepts).

    Raises:
        ValueError: If ``cik`` contains no digits.
        requests.RequestException: On a non-2xx status or undecodable body.
    """
    padded = _pad_cik(cik)
    facts = _sec_get_json(_COMPANY_FACTS_URL.format(cik=padded))
    # Resolve current filings through the SEC table; only the facts history is
    # extended. Never redirect submissions or discard the successor's filings.
    lineage = json.loads(Path(__file__).with_name("sec_filer_lineage.json").read_text())
    predecessors = lineage.get(padded, [])
    if not predecessors:
        return facts
    merged = deepcopy(facts)
    for predecessor in predecessors:
        old = _sec_get_json(_COMPANY_FACTS_URL.format(cik=predecessor["cik"]))
        for namespace, concepts in old.get("facts", {}).items():
            target = merged.setdefault("facts", {}).setdefault(namespace, {})
            for concept, node in concepts.items():
                for unit, rows in node.get("units", {}).items():
                    # Post-reorganization subsidiary reports need not describe
                    # the consolidated public company. Admit pre-change filings
                    # only; keep their original dates for PIT extraction.
                    eligible = [row for row in rows if row.get("filed")
                                and row["filed"] < predecessor["before"]]
                    if not eligible:
                        continue
                    destination = target.setdefault(concept, {"units": {}})
                    destination.setdefault("units", {}).setdefault(unit, []).extend(eligible)
    return merged
