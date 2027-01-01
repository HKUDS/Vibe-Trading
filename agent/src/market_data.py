"""Shared market data helpers for MCP and local agent tools."""

from __future__ import annotations

from src.utils.json_values import json_scalar as _json_safe
import json
import logging
import math
import re
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_MAX_ROWS = 250

# These are product identities, not evidence of listing dates or quotes.
_CN_DELIVERIES = {
    code: exchange
    for exchange, group in {
        "SHFE": "AU AG CU AL ZN PB NI SN SS RB HC FU BU",
        "CFFEX": "IF IC IH IM T TF TS TL",
        "INE": "SC LU NR",
        "DCE": "I J JM C CS M Y A P JD LH RR PG PP L V EG EB",
        "GFEX": "SI LC",
        "ZCE": "AP CF CJ CY FG MA OI PF PK RM SA SR TA UR",
    }.items()
    for code in group.split()
}


def china_delivery(query):
    """Bind exact delivery codes before providers can substitute a fuzzy equity hit."""
    from backtest.engines._market_hooks import _EXCHANGE_ALIASES, _is_china_futures

    key = re.sub(r"\s+", "", query.upper())
    key = re.sub(r"^(?:上期所|上海期货交易所)?螺纹钢(?:期货)?(?:RB)?", "RB", key)
    match = re.fullmatch(r"([A-Z]{1,2})([0-9]{3,4})(?:[.](\w+))?(?:合约)?", key)
    if not match:
        return None
    product, month, suffix = match.groups()
    venue = _CN_DELIVERIES.get(product)
    if not venue or not _is_china_futures(product + month):
        return None
    if suffix and _EXCHANGE_ALIASES.get(suffix, suffix) != venue:
        return [] if _is_china_futures(key) else None
    if not 1 <= int(month[-2:]) <= 12 or len(month) != (3 if venue == "ZCE" else 4):
        return []
    code = product + month
    return [dict(symbol=f"{code}.{venue}", name=code, type="future", market="futures",
                 exchange=venue, currency="CNY", source="contract_code")]



# Symbol -> preferred source. The matched source is a member of its market's
# fallback chain (registry.FALLBACK_CHAINS), so an unavailable preferred source
# still degrades gracefully to the rest of the chain. US equities route to the
# throttle-tolerant Yahoo public endpoint first (lower IP-ban risk than the
# yfinance SDK), A-shares and HK equities to the never-banned Tencent endpoint.
_SOURCE_PATTERNS = [
    (re.compile(r"^[A-Z0-9]{4}\.T$", re.I), "yahoo"),
    (re.compile(r"^local:", re.I), "local"),
    (re.compile(r"^\d{6}\.(SZ|SH|BJ)$", re.I), "tencent"),
    (re.compile(r"^[A-Z0-9&.\-]+\.US$", re.I), "yahoo"),
    (re.compile(r"^\d{3,5}\.HK$", re.I), "tencent"),
    # India: NSE (RELIANCE.NS) / BSE (500325.BO). Tickers may carry '&' and '-'
    # (e.g. M&M.NS, BAJAJ-AUTO.NS). Served by Yahoo's public chart endpoint.
    (re.compile(r"^[A-Z0-9&.\-]+\.(NS|BO)$", re.I), "yahoo"),
    # Canada: Toronto Stock Exchange (TD.TO) / TSX Venture (PNG.V).
    (re.compile(r"^[A-Z0-9&.\-]+\.(TO|V)$", re.I), "yahoo"),
    # Argentina: BYMA equities and CEDEARs use Yahoo's canonical .BA suffix.
    (re.compile(r"^[A-Z0-9&.\-]+\.BA$", re.I), "yahoo"),
    # Brazil: B3 equities, FIIs, ETFs and BDRs use Yahoo's canonical .SA suffix.
    (re.compile(r"^[A-Z0-9]+\.SA$", re.I), "yahoo"),
    # UK: London Stock Exchange (VOD.L, SHEL.L). Yahoo serves the suffix
    # verbatim; without this they fell through to the tushare default and were
    # routed to China-market loaders that cannot resolve them.
    (re.compile(r"^[A-Z0-9&.\-]+\.L$", re.I), "yahoo"),
    # Taiwan: TWSE (2330.TW) / TPEx (6488.TWO). Yahoo serves both suffixes
    # verbatim; without this they fell through to the tushare default and were
    # routed to China-market loaders that cannot resolve them.
    (re.compile(r"^[A-Z0-9]+\.TWO?$", re.I), "yahoo"),
    # Yahoo futures (GC=F, CL=F) and forex (EURUSD=X) suffix conventions —
    # served verbatim by Yahoo's public chart endpoint (#718). Without these,
    # such symbols fell through to the ``tushare`` default and were routed to
    # China-market loaders that cannot resolve them.
    (re.compile(r"^[A-Z0-9]+=F$", re.I), "yahoo"),
    (re.compile(r"^[A-Z]+=X$", re.I), "yahoo"),
    # Yahoo index symbols (^SPX, ^GSPC, ^FTSE, ^VIX, ...) — served verbatim,
    # same convention as =F/=X. Without this they fell to the tushare default.
    (re.compile(r"^\^[A-Za-z0-9.\-]+$", re.I), "yahoo"),
    # Korea: KOSPI (005930.KS) / KOSDAQ (247540.KQ), 6-digit codes. Served by
    # pykrx (KRX public data, no auth); registry falls back to Yahoo/yfinance.
    (re.compile(r"^\d{6}\.(KS|KQ)$", re.I), "pykrx"),
    (re.compile(r"^(?=[A-Z0-9]*[A-Z])[A-Z0-9]+-USDT$", re.I), "okx"),
    (re.compile(r"^(?=[A-Z0-9]*[A-Z])[A-Z0-9]+/USDT$", re.I), "ccxt"),
    # Iran: Nobitex IRT-quoted crypto pairs (BTCIRT / BTC-IRT). Toman-
    # denominated public UDF endpoint, no auth; explicit-source only (not in
    # the crypto fallback chain — non-IRT pairs would never resolve there).
    (re.compile(r"^[A-Z]+[-/]?IRT$", re.I), "nobitex"),
    # Iran: Wallex TMN-quoted crypto pairs (USDTTMN / USDT-TMN). Public UDF
    # endpoint, no auth; explicit-source only like nobitex.
    (re.compile(r"^[A-Z]+[-/]?TMN$", re.I), "wallex"),
    # Forex pairs and metals (EUR/USD, XAU/USD, EURUSD.FX). mt5 is the head of
    # the forex chain and degrades to akshare/yfinance via the registry when no
    # local MT5 terminal is attached. The 3-letter quote cannot collide with
    # the 4-letter /USDT crypto rule above.
    (re.compile(r"^[A-Z]{3}/[A-Z]{3}$", re.I), "mt5"),
    (re.compile(r"^[A-Z]{6}\.FX$", re.I), "mt5"),
]


def data_market(code: str) -> str:
    """Resolve a data identity without the legacy backtest A-share default.

    Raises:
        ValueError: No public market rule recognizes the symbol.
    """
    from backtest.engines._market_hooks import _detect_market, matched_market

    clean = code.strip().upper()
    if clean.startswith("LOCAL:"):
        return _detect_market(clean)
    market = matched_market(clean)
    if market is not None:
        return market
    if re.fullmatch(r"\d{6}(?:\.SS)?", clean):
        return "a_share"
    if re.fullmatch(r"[A-Z]+[-/]?(?:IRT|TMN)", clean):
        return "crypto"
    raise ValueError(f"Unsupported market identity: {code}. Use search_symbol to resolve a supported venue.")


def detect_source(code: str) -> str:
    """Infer the best loader source only for a recognized data identity."""
    from backtest.loaders.registry import FALLBACK_CHAINS

    clean = code.strip().upper()
    market = data_market(clean)
    for pattern, source in _SOURCE_PATTERNS:
        if pattern.match(clean):
            if source == "mt5" and market == "crypto":
                continue
            return source
    if market == "a_share":
        return "tushare"
    chain = FALLBACK_CHAINS.get(market, [])
    if not chain:
        raise ValueError(f"No data route for market: {market}")
    return chain[0]


# Same exact spelling as the Binance USD-M loader. Never collapse it to spot.
USDT_PERPETUAL = re.compile(r"[A-Z0-9]+-USDT-PERP", re.I)


def normalize_crypto_symbol(code: str) -> str:
    """Normalize stablecoin spot aliases without changing the requested quote asset."""
    cleaned = code.strip().upper()
    match = re.fullmatch(r"([A-Z0-9]+)[-/]?(USDT|USDC|BUSD)", cleaned)
    if not match or match.group(1).isdigit():
        return code
    return f"{match.group(1)}-{match.group(2)}"


def get_loader(source: str):
    """Get loader class via registry with fallback support."""
    from backtest.loaders.registry import get_loader_cls_with_fallback

    return get_loader_cls_with_fallback(source)


#: ISO-4217-style fiat codes. A pair whose BOTH legs are fiat is an FX pair,
#: never a crypto instrument — ``GBP/USD`` used to be classified as the crypto
#: pair "GBP-USD" (its quote leg USD is a crypto-connector quote asset) by the
#: symbol-search tool's pair classifier and by the grounding ledger's symbol
#: scanner, which then disagreed with the search result ("GBPUSD=X") and made
#: the identity gate flag a conflict. One canonicalization is shared here so
#: search, fetch and grounding all agree.
FIAT_CODES = frozenset(
    {
        "USD", "EUR", "GBP", "JPY", "CHF", "CNY", "CNH", "HKD", "AUD", "NZD",
        "CAD", "KRW", "INR", "SGD", "SEK", "NOK", "DKK", "MXN", "BRL", "ZAR",
        "TRY", "RUB", "PLN", "THB", "MYR", "IDR", "PHP", "VND", "ILS", "AED",
        "SAR", "EGP", "CZK", "HUF", "RON", "CLP", "COP", "PEN", "TWD", "CUP",
    }
)

#: Yahoo-served FX pair symbol forms, canonicalized to ``XXXYYY=X``.
_FX_PAIR_RE = re.compile(r"^(?P<base>[A-Z]{3})(?:/)?(?P<quote>[A-Z]{3})$", re.IGNORECASE)


def canonical_fx_pair(value: str) -> str | None:
    """Return a Yahoo FX pair in canonical ``XXXYYY=X`` form, or ``None``.

    Recognizes ``GBP/USD``, ``GBPUSD`` and ``GBPUSD=X`` (both legs must be
    fiat codes — ``ETH/USD`` and ``XAU/USD`` are not FX pairs) and returns
    the canonical spelling the market-data fetch layer serves directly.
    """
    clean = str(value or "").strip().upper()
    if clean.endswith("=X"):
        clean = clean[:-2]
    matched = _FX_PAIR_RE.fullmatch(clean)
    if not matched:
        return None
    base, quote = matched.group("base"), matched.group("quote")
    if base not in FIAT_CODES or quote not in FIAT_CODES:
        return None
    return f"{base}{quote}=X"


# Canadian venue-alias helper: TSX (.TO) <-> TSX Venture (.V).
#
# A Canadian issuer lists on exactly one of the two venues. When a listing
# moves (graduation TSX-V -> TSX, or the rarer reverse), Yahoo keeps only the
# current venue's symbol; the old one 404s (HIVE.V -> HIVE.TO after HIVE
# Digital Technologies graduated to the main board). ``fetch_market_data``
# uses this to retry the sibling suffix before recording a symbol as
# ``_unresolved``, so moved listings resolve without a manual yfinance detour.
_CA_SUFFIX_RE = re.compile(r"^(?P<base>[A-Z0-9&.\-]+)\.(?P<suffix>TO|V)$", re.I)


def _ca_venue_sibling(code: str) -> str | None:
    """Return the other Canadian venue's symbol for a ``.TO``/``.V`` code.

    ``HIVE.V`` -> ``HIVE.TO``, ``TD.TO`` -> ``TD.V``, ``BBD-B.TO`` ->
    ``BBD-B.V`` (hyphenated class base preserved). Returns ``None`` for any
    symbol that is not a Canadian ``.TO``/``.V`` ticker, so non-Canadian
    lookups are never touched by the venue fallback.
    """
    match = _CA_SUFFIX_RE.match(code.strip())
    if not match:
        return None
    sibling = "V" if match.group("suffix").upper() == "TO" else "TO"
    return f"{match.group('base')}.{sibling}"


def cap_rows(records: list, max_rows: int) -> list | dict[str, object]:
    """Bound a per-symbol row list to keep tool payloads within budget.

    Args:
        records: Source bars in sequence order.
        max_rows: Sampling threshold, or zero to return every bar.

    Returns:
        The full list or a sampled envelope with the two ending source bars.
    """
    n = len(records)
    if max_rows < 0:
        max_rows = DEFAULT_MAX_ROWS
    if max_rows == 0 or n <= max_rows:
        return records
    last_rows = records[-2:]
    step = math.ceil(n / max_rows)
    sampled = records[::step]
    if sampled[-1] is not records[-1]:
        sampled = sampled + [records[-1]]
    return {
        "rows": n,
        "returned": len(sampled),
        "truncated": True,
        "policy": f"every-{step}th-row (even stride; last bar pinned)",
        "hint": "narrow the date range, coarsen interval, or set max_rows=0 for all rows",
        "data": sampled,
        "last_rows": last_rows,
    }


#: The one adjustment a caller may request; omitting it keeps each source's
#: default caliber. The value is the provenance vocabulary itself
#: (``registry.price_caliber``), so a request and a stamp never disagree.
RAW_ADJUSTMENT = "raw"
#: Calibers a raw request may be served: unadjusted prices, or a market that
#: has no corporate actions to adjust for.
_UNADJUSTED_CALIBERS = frozenset({"raw", "na"})


def _check_adjustment(adjustment: str | None) -> None:
    """Refuse an adjustment request the fetch path does not implement.

    Args:
        adjustment: ``None`` for each source's default caliber, or ``"raw"``.

    Raises:
        ValueError: Any other value.
    """
    if adjustment not in (None, RAW_ADJUSTMENT):
        raise ValueError(f"adjustment must be omitted or {RAW_ADJUSTMENT!r}; got {adjustment!r}")


def _raw_route(loader_cls: type, source: str, market: str, symbol: str) -> str | None:
    """Say how a loader can serve unadjusted bars for one symbol.

    Args:
        loader_cls: The resolved loader class.
        source: The source name that loader serves under.
        market: The symbol's market.
        symbol: The requested symbol.

    Returns:
        ``"request"`` when the loader declares the market in ``raw_markets``
        and so honours ``fetch(..., adjustment="raw")``; ``"native"`` when its
        default series is already unadjusted there (an index, a raw source);
        ``None`` when it cannot serve raw bars and must be skipped.
    """
    from backtest.loaders.registry import price_caliber

    if market in getattr(loader_cls, "raw_markets", ()):
        return "request"
    if price_caliber(source, market, symbol) in _UNADJUSTED_CALIBERS:
        return "native"
    return None


def _fetch_market_data_direct(
    *,
    codes: list[str],
    start_date: str,
    end_date: str,
    source: str = "auto",
    interval: str = "1D",
    max_rows: int = DEFAULT_MAX_ROWS,
    loader_resolver: Callable[[str], type] = get_loader,
    fallback_chain_provider: Callable[[str], list[str]] | None = None,
    max_fallback_attempts: int = 5,
    include_provenance: bool = False,
    as_frames: bool = False,
    adjustment: str | None = None,
) -> dict[str, Any]:
    """Fetch normalized OHLCV data through the repository loader layer.

    ``as_frames`` retains the observed DataFrames for in-process analysis;
    row limits apply only to the JSON form.

    ``adjustment="raw"`` asks for unadjusted bars. A loader that declares the
    market in ``raw_markets`` is asked for them; a loader whose default series
    is already unadjusted is used as is; any other loader is skipped with the
    reason ``adjustment_unsupported`` so the chain moves on. A served frame
    whose caliber is not unadjusted is dropped the same way, so a raw request
    never returns adjusted prices. ``None`` keeps each source's default.

    When ``source="auto"`` (or any resolved source), if the chosen loader
    raises during :meth:`fetch` the call falls through to the next source in
    the market's :data:`backtest.loaders.registry.FALLBACK_CHAINS` (e.g. crypto
    OKX → Binance → CCXT → Yahoo). At most ``max_fallback_attempts`` retries
    are attempted before the symbol is recorded as ``_unresolved``.

    With ``include_provenance=True`` each symbol carries ``_provenance``
    metadata including ``volume_unit`` — the unit of the ``volume`` column as
    declared by the serving loader for that market (``"lots"`` = board lots of
    100 shares, ``"shares"`` = single shares, ``None`` = undeclared). Volume
    units are source- and market-dependent (HKUDS/Vibe-Trading#1062), so
    consumers must read this field instead of assuming a unit.
    """
    from backtest.engines._market_hooks import _detect_market
    from backtest.loaders.base import NoAvailableSourceError, resample_bars, source_interval
    from backtest.loaders.registry import (
        FALLBACK_CHAINS,
        _NO_NETWORK_FALLBACK_SOURCES,
        get_source_order_override,
        frame_caliber,
        price_caliber,
        refresh_source_order_overrides,
    )

    _check_adjustment(adjustment)

    # Pick up MARKET_DATA_ORDER_* overrides that appeared after this module's
    # import (e.g. ~/.vibe-trading/.env loaded lazily, or a Settings PUT in
    # another code path). Snapshot-gated: no-op when nothing changed.
    refresh_source_order_overrides()

    results: dict[str, Any] = {}
    provenance: dict[str, dict[str, Any]] = {}
    diagnostics: dict[str, list[dict[str, str]]] = {}
    result_aliases = {
        code: code.split(":", 1)[1]
        if code.lower().startswith("local:")
        else code
        for code in codes
    }

    groups: dict[tuple[str, str], list[str]] = {}
    for code in codes:
        try:
            market = data_market(code)
        except ValueError as exc:
            diagnostics[code] = [{"source": "router", "reason": "unsupported_market", "detail": str(exc)}]
            continue
        src = detect_source(code) if source == "auto" else source
        groups.setdefault((src, market), []).append(code)

    def _chain_for(src: str, market: str) -> list[str]:
        """Return the ordered fallback chain for ``src``.

        Prefers the chain of the symbol's own market when ``src`` is a member
        of it. Matching by source name alone is ambiguous — ``yahoo`` appears
        in the US, HK, India and Korea chains, and a first-match lookup would
        send HK symbols down the US chain, exhausting the attempt budget on
        US-only sources.

        Falls back to ``[src]`` so an explicit source outside any chain still
        gets at least one attempt.
        """
        if fallback_chain_provider is not None:
            return fallback_chain_provider(src)
        market_chain = FALLBACK_CHAINS.get(market, [])
        if src in market_chain:
            return market_chain
        return [src]

    def _fetch_via_chain(
        src: str, market: str, src_codes: list[str]
    ) -> tuple[dict[str, Any], str | None, type | None, dict[str, tuple[str, type]]]:
        """Run the ordered source chain for one group, per symbol.

        Returns ``(data_map, used_source, provider_cls, symbol_sources)`` —
        ``data_map`` keyed by requested symbol -> OHLCV non-empty frame, ``used_source``/``provider_cls`` the first source that served
        anything (``None`` when every attempt failed), and ``symbol_sources``
        mapping each served symbol to the source that actually served it. A
        partially successful attempt no longer stops the walk: symbols the
        loader omitted are retried down the chain and merged in.
        """
        chain = _chain_for(src, market)
        # An env-configured order override (MARKET_DATA_ORDER_<MARKET>, set
        # via the Settings page) rewrites the attempt order for auto-detected
        # sources: the override list IS the attempt order, so a user who put
        # tushare first actually starts there. Guards: explicit source
        # requests stay src-first and the fallback_chain_provider test hook wins.
        # Sources in _NO_NETWORK_FALLBACK_SOURCES never walk the chain. For
        # example, an explicit FMP request cannot return Yahoo data on a 403 (#1270).
        if src in _NO_NETWORK_FALLBACK_SOURCES:
            candidates = [src]
            override = None
        else:
            override = (
                get_source_order_override(market)
                if source == "auto"
                and fallback_chain_provider is None
                else None
            )
            candidates = (
                list(override)
                if override is not None and src in override
                else [src, *chain]
            )
        # Deduplicate (preserving order), then cap the attempt budget.
        attempts: list[str] = []
        for candidate in candidates:
            if candidate not in attempts:
                attempts.append(candidate)
        attempts = attempts[: max(1, max_fallback_attempts)]

        data_map: dict[str, Any] = {}
        symbol_sources: dict[str, tuple[str, type]] = {}
        used_source: str | None = None
        provider_cls: type | None = None
        remaining = list(dict.fromkeys(src_codes))
        attempted_providers: set[str] = set()
        def record(symbols: list[str], candidate: str, reason: str) -> None:
            for symbol in symbols:
                diagnostics.setdefault(symbol, []).append({"source": candidate, "reason": reason})

        for attempt_src in attempts:
            if not remaining:
                break
            try:
                loader_cls = loader_resolver(attempt_src)
            except NoAvailableSourceError as exc:
                record(remaining, attempt_src, "source_unavailable")
                logger.debug("loader %r unavailable: %s", attempt_src, exc)
                continue
            except Exception as exc:  # noqa: BLE001 — resolver may raise for non-network reasons
                record(remaining, attempt_src, "source_unavailable")
                logger.debug("loader %r resolver failed: %s", attempt_src, exc)
                continue
            serving_source = getattr(loader_cls, "name", None) or attempt_src
            if serving_source in attempted_providers:
                continue
            attempted_providers.add(serving_source)
            attempt_symbols = remaining
            fetch_options: dict[str, str] = {}
            if adjustment is not None:
                routes = {symbol: _raw_route(loader_cls, serving_source, market, symbol) for symbol in remaining}
                record([symbol for symbol, route in routes.items() if route is None],
                       serving_source, "adjustment_unsupported")
                attempt_symbols = [symbol for symbol in remaining if routes[symbol] is not None]
                if not attempt_symbols:
                    continue
                if "request" in routes.values():
                    fetch_options["adjustment"] = adjustment
            try:
                loader = loader_cls()
                # Weekly and monthly bars are built from daily ones (#1479).
                loader_symbols = {symbol: normalize_crypto_symbol(symbol) for symbol in attempt_symbols}
                from src.data_gateway.reads import managed_reader

                fetch = loader.fetch
                if not getattr(fetch, "gateway_public_read", False):
                    fetch = managed_reader(fetch)
                fetched = fetch(
                    list(dict.fromkeys(loader_symbols.values())), start_date, end_date,
                    interval=source_interval(interval), **fetch_options,
                )
                partial = {
                    code: resample_bars(frame, interval) if hasattr(frame, "groupby") else frame
                    for code, frame in {
                        **(fetched or {}),
                        **{original: fetched[normalized] for original, normalized in loader_symbols.items()
                           if original != normalized and normalized in (fetched or {})},
                    }.items()
                    if frame is not None and not getattr(frame, "empty", False)
                }
                partial = {code: frame for code, frame in partial.items()
                           if frame is not None and not getattr(frame, "empty", False)}
                for original, normalized in loader_symbols.items():
                    if original != normalized and normalized not in remaining:
                        partial.pop(normalized, None)
            except Exception as exc:  # noqa: BLE001 — contained per-symbol fallback
                record(attempt_symbols, serving_source, "fetch_failed")
                logger.error(
                    "market-data loader %r failed for %s; trying next source in chain: %s",
                    attempt_src, attempt_symbols, exc,
                )
                continue
            rejected: list[str] = []
            if adjustment is not None:
                # The request is checked against what was served, not what the
                # loader declared: a frame stamped adjusted never passes as raw.
                rejected = [
                    symbol for symbol, frame in partial.items()
                    if frame_caliber(frame, serving_source, market, symbol) not in _UNADJUSTED_CALIBERS
                ]
                for symbol in rejected:
                    partial.pop(symbol)
                record(rejected, serving_source, "adjustment_unsupported")
            for symbol in attempt_symbols:
                if market == "crypto" and symbol in partial:
                    quote = getattr(partial[symbol], "attrs", {}).get("quote_currency")
                    expected = loader_symbols[symbol].rpartition("-")[2]
                    if quote and expected in {"USDC", "BUSD", "USDT"} and str(quote).upper() != expected:
                        partial.pop(symbol)
                        record([symbol], serving_source, "quote_currency_mismatch")
                elif symbol not in partial and symbol not in rejected:
                    failure = getattr(loader, "fetch_errors", {}).get(loader_symbols[symbol], "no_data")
                    record([symbol], serving_source, failure)
            if not partial:
                continue
            # The resolver can substitute an unavailable optional loader before
            # fetch runs. Attribute every returned symbol to its actual provider.
            serving_source = getattr(loader_cls, "name", None) or attempt_src
            if used_source is None:
                used_source = serving_source
                provider_cls = loader_cls
            for symbol, df in partial.items():
                data_map[symbol] = df
                symbol_sources[symbol] = (serving_source, loader_cls)
            remaining = [symbol for symbol in remaining if symbol not in partial]

        if used_source and used_source != src:
            logger.info(
                "market-data source %r unavailable for %s; fell back to %r",
                src, src_codes, used_source,
            )
        served_elsewhere = sorted(
            {serve_src for serve_src, _ in symbol_sources.values()} - {used_source}
        )
        if served_elsewhere:
            logger.info(
                "market-data per-symbol fallback: %s served the remaining symbols %r could not",
                served_elsewhere, src,
            )
        return data_map, used_source, provider_cls, symbol_sources

    def _emit(
        symbol: str,
        df: Any,
        *,
        src: str,
        used_source: str | None,
        provider_cls: type | None,
        market: str,
        extra_provenance: dict[str, Any] | None = None,
    ) -> None:
        """Normalize one symbol's frame into ``results`` (+ provenance)."""
        records = [] if as_frames else df.reset_index().to_dict(orient="records")
        for row in records:
            for key, value in row.items():
                row[key] = _json_safe(value)
        results[symbol] = df if as_frames else cap_rows(records, max_rows)
        if include_provenance:
            volume_units = getattr(provider_cls, "volume_units", None) or {}
            frame_attrs = getattr(df, "attrs", None)
            frame_attrs = frame_attrs if isinstance(frame_attrs, dict) else {}
            currency_conversion = frame_attrs.get("currency_conversion")
            if not isinstance(currency_conversion, str) or not currency_conversion:
                currency_conversion = "none"
            entry: dict[str, Any] = {
                "source": used_source or src,
                "requested_source": source,
                "detected_source": src,
                "fallback_used": bool(used_source and used_source != src),
                "currency_conversion": currency_conversion,
                "volume_unit": volume_units.get(market),
                # A loader that converted its series reports the caliber it
                # actually served on the frame; the static (source, market)
                # table is the fallback for unconverted data (#1541).
                "adjustment": frame_caliber(df, used_source or src, market, symbol),
            }
            quote_currency = frame_attrs.get("quote_currency")
            if isinstance(quote_currency, str) and quote_currency:
                entry["quote_currency"] = quote_currency
                entry["quote_currency_basis"] = "source_metadata"
            elif market == "a_share" or market.endswith("_equity"):
                # Settlement currency is not a crypto quote asset (USDT != USD).
                # Only equity market contracts fill an absent source declaration.
                from backtest.engines._market_hooks import code_currency, matched_market

                clean = symbol.strip().upper()
                if not clean.startswith("LOCAL:") and (
                    matched_market(clean) is not None or re.fullmatch(r"\d{6}(?:\.SS)?", clean)
                ):
                    currency = code_currency(clean)
                    if not currency.startswith("UNKNOWN"):
                        entry["quote_currency"] = currency
                        entry["quote_currency_basis"] = "instrument_market_contract"
            for field in ("timezone", "timestamp_basis"):
                if isinstance(frame_attrs.get(field), str) and frame_attrs[field]:
                    entry[field] = frame_attrs[field]
            if extra_provenance:
                entry.update(extra_provenance)
            provenance[symbol] = entry

    for (src, market), src_codes in groups.items():
        data_map, used_source, provider_cls, symbol_sources = _fetch_via_chain(
            src, market, src_codes
        )
        for symbol, df in data_map.items():
            symbol_source, symbol_provider_cls = symbol_sources.get(
                symbol, (used_source, provider_cls)
            )
            _emit(
                symbol, df,
                src=src, used_source=symbol_source, provider_cls=symbol_provider_cls,
                market=market,
            )

    unresolved = [
        code
        for code in codes
        if code not in results and result_aliases[code] not in results
    ]

    # Canadian venue-alias fallback: TSX (.TO) <-> TSX Venture (.V).
    #
    # A company lists on TSX or TSX-V, never both, so when one venue's symbol
    # fails to resolve (e.g. Yahoo 404s HIVE.V after the issuer graduated to
    # the main board), the sibling suffix is the only plausible re-listing.
    # Retry the sibling through the same market chain before giving up, and
    # key the result under the ORIGINAL requested symbol so the grounding/
    # identity gate and callers still see evidence for exactly what was asked.
    if unresolved:
        for code in list(unresolved):
            sibling = _ca_venue_sibling(code)
            if sibling is None:
                continue
            src = detect_source(code) if source == "auto" else source
            if src in _NO_NETWORK_FALLBACK_SOURCES:
                # Explicit requests for these sources must not silently
                # fall through to a network loader (registry contract).
                continue
            market = _detect_market(code)
            if sibling in results:
                # The sibling was already requested and resolved in this run —
                # alias its bars under the requested code (no extra fetch).
                results[code] = results[sibling]
                if include_provenance:
                    base = provenance.get(sibling, {})
                    provenance[code] = {
                        "source": base.get("source", src),
                        "requested_source": source,
                        "detected_source": src,
                        "fallback_used": True,
                        "currency_conversion": "none",
                        "volume_unit": base.get("volume_unit"),
                        "adjustment": base.get("adjustment", price_caliber(src, market, code)),
                        "venue_fallback": True,
                        "resolved_symbol": sibling,
                    }
                logger.info(
                    "market-data venue alias %s -> %s (source=%s)", code, sibling, src,
                )
                unresolved.remove(code)
                continue
            # Sibling not already resolved — targeted re-fetch of just that
            # symbol through the same market's source chain.
            sibling_data, used_source, provider_cls, _ = _fetch_via_chain(
                src, market, [sibling]
            )
            if sibling_data:
                df = next(iter(sibling_data.values()))
                if df is not None and not df.empty:
                    _emit(
                        code, df,
                        src=src, used_source=used_source, provider_cls=provider_cls,
                        market=market,
                        extra_provenance={
                            "venue_fallback": True,
                            "resolved_symbol": sibling,
                        },
                    )
                    logger.info(
                        "market-data venue fallback %s -> %s (source=%s)",
                        code, sibling, src,
                    )
                    unresolved.remove(code)

    if unresolved:
        results["_unresolved"] = unresolved
    if include_provenance and provenance:
        results["_provenance"] = provenance
    if unresolved:
        recovery = (
            "Use search_symbol to confirm the symbol and venue; check supported history/interval. source_unavailable means "
            "the source needs configuration or an optional dependency; fetch_failed means "
            "the request failed; network_failure means a transport error; no_data means that source returned no bars for this range. "
            "For recent intraday bars, narrow the date range or request daily bars."
        )
        if adjustment is not None:
            recovery += (
                f" adjustment_unsupported means that source cannot serve adjustment={adjustment!r} bars "
                "and was skipped rather than return adjusted ones."
            )
        results["_diagnostics"] = {
            code: {"attempts": diagnostics.get(code, []), "recovery": recovery} for code in unresolved
        }

    return results


def fetch_market_data(
    *, codes: list[str], start_date: str, end_date: str, source: str = "auto",
    interval: str = "1D", max_rows: int = DEFAULT_MAX_ROWS,
    loader_resolver: Callable[[str], type] = get_loader,
    fallback_chain_provider: Callable[[str], list[str]] | None = None,
    max_fallback_attempts: int = 5, include_provenance: bool = False,
    as_frames: bool = False, adjustment: str | None = None,
) -> dict[str, Any]:
    """Read public snapshots through the same gateway used by pages and streams.

    Full analysis frames and explicit resolver integrations retain the loader
    contract; registered loaders still acquire through the gateway source pool.
    Gateway source workers call the raw normalizer inline, avoiding recursion.

    Args:
        codes: Requested symbols.
        start_date: Inclusive ``YYYY-MM-DD`` start.
        end_date: Inclusive ``YYYY-MM-DD`` end.
        source: Loader name, or ``"auto"`` to route by symbol with fallback.
        interval: Bar size.
        max_rows: Per-symbol JSON row cap (0 = all rows).
        loader_resolver: Source name -> loader class.
        fallback_chain_provider: Test hook replacing the market chain.
        max_fallback_attempts: Attempt budget per group.
        include_provenance: Attach the per-symbol ``_provenance`` block.
        as_frames: Return DataFrames instead of JSON rows.
        adjustment: ``None`` for each source's default caliber, ``"raw"`` for
            unadjusted bars only (see :func:`_fetch_market_data_direct`).

    Returns:
        Per-symbol bars plus ``_provenance`` / ``_unresolved`` /
        ``_diagnostics`` metadata. Sampled symbol values carry the source
        series' final two bars in a separate ``last_rows`` field.

    Raises:
        ValueError: ``adjustment`` is neither ``None`` nor ``"raw"``.
    """
    from src.data_gateway import get_gateway
    from src.data_gateway.reads import owned_source

    _check_adjustment(adjustment)
    params = dict(codes=codes, start_date=start_date, end_date=end_date,
                  source=source, interval=interval, max_rows=max_rows)
    if adjustment is not None:
        # Added only when requested, so a default request keeps its gateway
        # cache identity and a raw one is keyed apart from it.
        params["adjustment"] = adjustment
    default_resolver = loader_resolver is get_loader or getattr(loader_resolver, "gateway_default_resolver", False)
    if (owned_source.get() or as_frames or max_rows == 0 or not default_resolver
            or fallback_chain_provider is not None or max_fallback_attempts != 5):
        return _fetch_market_data_direct(
            **params, loader_resolver=loader_resolver,
            fallback_chain_provider=fallback_chain_provider,
            max_fallback_attempts=max_fallback_attempts,
            include_provenance=include_provenance, as_frames=as_frames,
        )
    response = get_gateway().bars(**params, include_provenance=True)
    payload = response.get("data")
    if not isinstance(payload, dict):
        payload = {"_unresolved": list(codes), "_diagnostics": {
            code: [{"source": "gateway", "reason": "gateway_unavailable",
                    "detail": response.get("error", "Data unavailable")}]
            for code in codes
        }}
    if not include_provenance:
        payload.pop("_provenance", None)
    # Keep the observed reader schema: gateway status never masquerades as a
    # symbol or as a measured market value in the grounding ledger.
    return payload


def fetch_market_data_json(**kwargs: Any) -> str:
    """Fetch market data and return strict JSON.

    When no requested symbol returned data the envelope says so with
    ``status: error``: a bare ``{"_unresolved": [...]}`` classified as a
    successful call, so the agent loop neither refused an identical retry nor
    told the model to change the request. ``_unresolved`` and ``_provenance``
    stay, so grounding still records each symbol as unavailable. The dict API
    (``fetch_market_data``) is unchanged for in-process callers.

    Args:
        **kwargs: :func:`fetch_market_data` arguments. A refused
            ``adjustment="raw"`` request is named in the error text.

    Returns:
        The payload as strict JSON text.

    Raises:
        ValueError: An unsupported ``adjustment``.
    """
    payload = fetch_market_data(**kwargs)
    unresolved = payload.get("_unresolved") or []
    if unresolved and not any(not str(key).startswith("_") for key in payload):
        error = (
            f"No data returned for any requested symbol: {', '.join(map(str, unresolved))} "
            f"({kwargs.get('start_date')}..{kwargs.get('end_date')}, "
            f"source={kwargs.get('source', 'auto')}). Check the symbol suffix and the date "
            "range or try another source. Read _diagnostics for attempted sources and recovery steps."
        )
        if kwargs.get("adjustment") is not None:
            error += (
                f" adjustment={kwargs['adjustment']!r} was requested: a source that cannot serve "
                "unadjusted bars refuses (adjustment_unsupported) instead of returning adjusted ones."
            )
        payload = {"status": "error", "error_code": "no_market_data", "error": error, **payload}
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
