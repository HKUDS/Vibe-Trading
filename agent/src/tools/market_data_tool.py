"""Local market data tool backed by the shared loader layer."""

from __future__ import annotations

import json
import math
import re
from datetime import date, datetime

from typing import Any

from src.agent.tools import BaseTool, FileBoundTool
from src.market_data import DEFAULT_MAX_ROWS, RAW_ADJUSTMENT, fetch_market_data_json
from backtest.engines._market_hooks import _detect_market
from backtest.loaders.registry import VALID_SOURCES
from backtest.runner import _VALID_INTERVALS

# Canonical-case lookup. ``_VALID_INTERVALS`` mixes cases ("1m" minutes vs
# "1M" months, "1H" hours), so a plain ``.upper()`` fold is unsafe: it maps
# "1m" and "1M" onto one key, and before monthly bars existed it answered a
# monthly question with minute bars (#1480). A case-exact match wins first in
# ``_canonicalize_interval``; this fold only serves the unambiguous variants
# ("1d" -> "1D", "30M" -> "30m", "1w" -> "1W"), and a minute token whose upper
# case is itself an interval ("1m" -> "1M") is left out of it.
_INTERVAL_CANON = {
    v.upper(): v for v in _VALID_INTERVALS if v.upper() == v or v.upper() not in _VALID_INTERVALS
}
# The yfinance spellings the technical-indicator tool has always documented.
_INTERVAL_CANON.update({"1WK": "1W", "1MO": "1M"})


def _canonicalize_interval(raw: str) -> str | None:
    """Resolve a user interval spelling to the canonical loader form.

    A case-exact match against ``_VALID_INTERVALS`` wins first, so the minute
    interval ``"1m"`` and the monthly ``"1M"`` are never conflated by the case
    fold (#1480). Falls back to ``_INTERVAL_CANON`` for unambiguous case
    variants (``"1d"`` -> ``"1D"``, ``"30M"`` -> ``"30m"``, ``"1wk"`` -> ``"1W"``).

    Args:
        raw: Interval string as supplied by the caller.

    Returns:
        The canonical interval token, or ``None`` when not served.
    """
    token = raw.strip()
    if token in _VALID_INTERVALS:
        return token
    return _INTERVAL_CANON.get(token.upper())


# Source allow-list derived from the shared loader registry (the same set the
# backtest tool validates against), so the MCP/agent-facing surface can never
# silently drop a loader the registry serves. Sorted for a stable schema.
_SOURCE_ENUM = sorted(VALID_SOURCES)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _error(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


def _valid_iso_date(value: str) -> bool:
    """True only for strict ``YYYY-MM-DD`` calendar dates.

    ``date.fromisoformat`` alone is not enough: on Python 3.11+ it also
    accepts the compact ``YYYYMMDD`` form, which loaders downstream reject
    or mis-parse. Enforce the exact shape first, then the calendar.
    """
    if not _ISO_DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _matches_daily_window(payload, window):
    """Check normalized bars before a fixed investigation can cite or export them."""
    symbol, start, end, _ = window
    if not isinstance(payload, dict) or {key for key in payload if not key.startswith("_")} != {symbol}:
        return False
    rows = payload[symbol]
    if not isinstance(rows, list) or not rows:
        return False
    previous = None
    for row in rows:
        if not isinstance(row, dict) or row.get("symbol", symbol) != symbol:
            return False
        close = row.get("close")
        if type(close) not in (int, float) or not math.isfinite(close) or close <= 0:
            return False
        raw = row.get("trade_date")
        if not isinstance(raw, str) or not _valid_iso_date(raw[:10]):
            return False
        try:
            day = datetime.fromisoformat(raw).date()
        except ValueError:
            return False
        if not start <= day <= end or (previous is not None and day <= previous):
            return False
        previous = day
    return True


_WINDOW_ERROR = "Expected one ordered daily series inside the research dates. Check source coverage and retry."


class MarketDataTool(FileBoundTool, BaseTool):
    """Fetch normalized OHLCV data through repository loaders."""

    research_window = None
    name = "get_market_data"
    background_safe = True
    use_user_date_window = True
    description = (
        "Fetch normalized OHLCV price bars (stock, ETF, index, crypto) through the unified data gateway "
        "rather than direct yfinance/OKX/Tushare scripts; compute on the returned artifacts. "
        "With a task workspace the bars are also exported to CSV by default (with currency/source metadata, "
        "row count and checksum). "
        "Volume units depend on the source: read per-symbol _provenance.volume_unit "
        "('lots' = 100-share board lots from A-share sources, 'shares' from HK/US sources, "
        "null = undeclared) before comparing volumes. Price caliber depends on it too: read "
        "_provenance.adjustment ('raw' / 'split' / 'split_dividend' / 'split_dividend_additive' / 'na' / "
        "'unknown') before comparing price levels across symbols. 'split_dividend_additive' (the A-share "
        "qfq of Tencent, Eastmoney, AKShare) shifts the price level for dividends instead of scaling "
        "it, so it is not on the same scale as 'split_dividend'."
    )
    catalog_summary = "OHLCV price bars for stocks, ETFs, indexes and crypto from the data gateway; for bulk history use history_data."
    parameters = {
        "type": "object",
        "properties": {
            "run_dir": {"type": "string", "description": "Workspace for a saved full JSON result usable by quantlib_call; injected in agent sessions."},
            "export_csv": {
                "type": "boolean", "default": True,
                "description": "Default true when run_dir is available. Save a CSV of the returned rows (OHLCV, currency, source, adjustment, sampling flags); no extra fetch. Returns path, columns, rows, checksum. Sampling cap still applies; max_rows=0 for all rows in a bounded window.",
            },
            "codes": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    'Symbols, e.g. ["AAPL.US"], ["700.HK"], ["TD.TO"], '
                    '["7203.T"], ["SAP.DE"], ["BTC-USDT"].'
                ),
            },
            "start_date": {
                "type": "string",
                "description": "Analysis start, YYYY-MM-DD. The runtime enforces explicit user ranges; put calculation history in warmup_start_date, not here.",
            },
            "end_date": {
                "type": "string",
                "description": "End date, YYYY-MM-DD.",
            },
            "warmup_start_date": {
                "type": "string",
                "description": "Earlier YYYY-MM-DD for indicator/rolling-return warmup: returns the prefix through end_date, start_date unchanged. Omit for close snapshots or CSV exports without lookback calculations.",
            },
            "source": {
                "type": "string",
                "enum": _SOURCE_ENUM,
                "description": (
                    "Data source; 'auto' (default) detects from symbol format with fallback. "
                    "'gildata' only if the user asks for Gildata quotes (needs a token "
                    "and the market quotes opt-in; no fallback either way); "
                    "'longbridge' for US/HK via Longbridge OpenAPI (needs credentials). "
                    "Free: yfinance/yahoo (US/HK/JP/CA; .T, .TO/.V), "
                    "okx/ccxt/binance (crypto), baostock/tencent/eastmoney/sina/akshare "
                    "(A-shares), futu (HK/A via local FutuOpenD), pykrx "
                    "(KRX daily bars for .KS/.KQ; optional package, else Korea falls back to yahoo). "
                    "Key-gated: tushare (A-shares), finnhub/alphavantage/tiingo/fmp (US/global). "
                    "india_broker: read-only Shoonya/Dhan bars for .NS/.BO. "
                    "mt5: forex/metals from a local MetaTrader 5 terminal (Windows; EUR/USD, XAUUSD.FX). "
                    "local: your own CSV/Parquet/DuckDB files."
                ),
                "default": "auto",
            },
            "interval": {
                "type": "string",
                "description": (
                    "Bar size: 1m/5m/15m/30m/1H/4H/1D, or 1W/1M for weekly/monthly "
                    "bars built from daily ones (1M is a month, 1m a minute)."
                ),
                "default": "1D",
            },
            "adjustment": {
                "type": "string",
                "enum": [RAW_ADJUSTMENT],
                "description": "Omit for each source's default caliber; 'raw' returns only unadjusted bars from sources that can serve them, else an error.",
            },
            "max_rows": {
                "type": "integer",
                "description": "Per-symbol sampling cap, including saved JSON. For a bounded day of minute bars needed for calculations use 0 on the FIRST call (a small cap saves only sampled rows). Large downloads: history_data.",
                "default": DEFAULT_MAX_ROWS,
            },
        },
        "required": ["codes", "start_date", "end_date"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        """Validate inputs, then fetch and return strict JSON.

        Args:
            **kwargs: ``codes``, ``start_date``, ``end_date``, optional
                ``source``, ``interval``, ``max_rows``, ``adjustment``
                (``"raw"`` for unadjusted bars only), and (internal,
                MCP-only) ``loader_resolver`` — the resolver the MCP server
                injects so its own loader-hook contract is preserved.

        Returns:
            Strict JSON envelope with per-symbol OHLCV panels plus
            ``_provenance``, or an error envelope on invalid inputs.
        """
        codes = kwargs.get("codes")
        if not isinstance(codes, list) or not codes:
            return _error("codes must be a non-empty list of strings")
        if any(not isinstance(code, str) or not code.strip() for code in codes):
            return _error("every code must be a non-empty string")
        codes = [code.strip() for code in codes]

        start_date = kwargs.get("start_date")
        end_date = kwargs.get("end_date")
        if not isinstance(start_date, str) or not start_date.strip():
            return _error("start_date must be a non-empty YYYY-MM-DD string")
        if not isinstance(end_date, str) or not end_date.strip():
            return _error("end_date must be a non-empty YYYY-MM-DD string")
        start_date = start_date.strip()
        end_date = end_date.strip()
        if not _valid_iso_date(start_date) or not _valid_iso_date(end_date):
            return _error("start_date and end_date must be valid YYYY-MM-DD dates")
        if start_date > end_date:
            return _error(
                f"start_date ({start_date}) must not be after end_date ({end_date})"
            )

        warmup_start = kwargs.get("warmup_start_date")
        if warmup_start is not None:
            if not isinstance(warmup_start, str) or not _valid_iso_date(warmup_start):
                return _error("warmup_start_date must be a YYYY-MM-DD date")
            if warmup_start >= start_date:
                return _error("warmup_start_date must precede the analysis start_date")

        source = kwargs.get("source", "auto")
        if source not in _SOURCE_ENUM:
            return _error(f"source must be one of {_SOURCE_ENUM}")
        if source == "auto":
            # Only what the market detector reads as a US equity: a Chinese
            # futures code (RB0, IF2412) or a joined crypto pair (BTCUSDT) has
            # the same shape and is served without any suffix.
            bare_us = [
                code for code in codes
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9.\-]*", code)
                and "." not in code
                and "-" not in code
                and _detect_market(code) == "us_equity"
            ]
            if bare_us:
                return _error(
                    "US equity symbols must include the .US suffix, "
                    f"for example AAPL.US; received {bare_us}"
                )

        interval = kwargs.get("interval", "1D")
        if not isinstance(interval, str):
            return _error("interval must be a string like '1D', '1H', '4H', '30m'")
        interval_token = interval.strip()
        normalized_interval = _canonicalize_interval(interval_token)
        if normalized_interval is None:
            return _error(
                f"interval must be one of {sorted(_VALID_INTERVALS)} (case-insensitive, "
                f"except that 1m is one minute and 1M one month); got {interval!r}"
            )

        max_rows = kwargs.get("max_rows", DEFAULT_MAX_ROWS)
        if not isinstance(max_rows, int) or isinstance(max_rows, bool):
            return _error("max_rows must be a non-negative integer (0 = all rows)")
        if max_rows < 0:
            # P07 contract (test_get_market_data_size.py::G3ii): a negative
            # cap is invalid but must never become unbounded — the loader
            # layer clamps it to the default cap. Keep that observable
            # behavior here so both surfaces agree.
            max_rows = DEFAULT_MAX_ROWS

        adjustment = kwargs.get("adjustment")
        if adjustment is not None and adjustment != RAW_ADJUSTMENT:
            return _error(f"adjustment must be omitted or {RAW_ADJUSTMENT!r}; got {adjustment!r}")

        export_csv = kwargs.get("export_csv", True)
        if not isinstance(export_csv, bool):
            return _error("export_csv must be a boolean")
        if export_csv and not kwargs.get("run_dir") and "export_csv" not in kwargs:
            export_csv = False  # Direct legacy callers without an artifact workspace.
        if export_csv:
            from src.tools.path_utils import safe_run_dir

            if not kwargs.get("run_dir"):
                return _error("export_csv requires an authorized run_dir workspace")
            try:
                safe_run_dir(str(kwargs["run_dir"]), roots=self.roots)
            except ValueError as exc:
                return _error(str(exc))

        fetch_kwargs: dict[str, Any] = {
            "codes": codes,
            "start_date": warmup_start or start_date,
            "end_date": end_date,
            "source": source,
            "interval": normalized_interval,
            "max_rows": max_rows,
            "include_provenance": True,
        }
        if adjustment is not None:
            fetch_kwargs["adjustment"] = adjustment
        loader_resolver = kwargs.get("loader_resolver")
        if loader_resolver is not None:
            fetch_kwargs["loader_resolver"] = loader_resolver
        from src.product.result_artifacts import persist_calculation_result
        from src.data_gateway.bar_summary import summarize_bars

        payload = json.loads(fetch_market_data_json(**fetch_kwargs))
        if self.research_window and not _matches_daily_window(payload, self.research_window):
            return _error(_WINDOW_ERROR)
        if warmup_start or isinstance(kwargs.get("_user_date_window"), dict):
            payload["_request_window"] = {
                "analysis_start": start_date, "analysis_end": end_date,
                "acquisition_start": warmup_start or start_date, "acquisition_end": end_date,
                "warmup_start_date": warmup_start,
            }
            if isinstance(kwargs.get("_user_date_window"), dict):
                payload["_request_window"]["normalization"] = kwargs["_user_date_window"]
        summary = summarize_bars(payload, normalized_interval)
        if summary:
            payload["_summary"] = summary
            payload["_data_layout"] = {
                "symbol_values": "list of bar objects; sampled values are {rows, returned, truncated, data: [bar objects]}",
                "metadata_keys": "underscore-prefixed; _provenance is keyed by symbol",
                "bar_fields": ["trade_date", "open", "high", "low", "close", "volume"],
            }
        return persist_calculation_result(
            json.dumps(payload, ensure_ascii=False), kwargs.get("run_dir"), export_csv=export_csv,
            roots=self.roots,
        )
