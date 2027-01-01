"""Yahoo Finance loader: free, no-auth US/HK equity OHLCV via direct HTTP.

Wraps the shared :mod:`backtest.loaders.yahoo_client` (the public v8 chart
endpoint) rather than the ``yfinance`` package, so it pulls in no new
dependency and shares the process-wide throttle/session that keeps Yahoo from
IP-rate-limiting us. Covers US equities (``AAPL.US``), HK equities
(``00700.HK``), Canadian equities (``TD.TO`` / ``PNG.V``), and Vietnamese
equities (``VIC.VN``); the client maps each project symbol to Yahoo's ticker
form.

Yahoo officially lists HOSE under ``.VN``; HNX and UPCOM are not supported.

The chart endpoint returns each bar's ``trade_date`` as an epoch-second
timestamp; this loader converts those to a tz-naive ``DatetimeIndex`` and clips
the ascending series to the requested inclusive date window.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Dict, List, Optional

import pandas as pd

from backtest.loaders import yahoo_client
from backtest.loaders._hk_minutes import _coverage, _hk_minutes, _hk_volume
from backtest.loaders.base import (
    cached_loader_fetch,
    acquisition_error_kind,
    is_intraday_interval,
    label_intraday_bars,
    normalize_declared_quote_currency,
    validate_date_range,
)
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

_OHLCV_COLUMNS = ("open", "high", "low", "close", "volume")

# Project interval -> Yahoo chart interval. Unmapped intervals fall back to
# lowercasing so an explicit ``5m``/``1h`` still reaches Yahoo unchanged.
_INTERVAL_MAP = {
    "1D": "1d",
    "1H": "1h",
    # Yahoo chart has no 4h bar; fetch hourly bars and aggregate like yfinance.
    "4H": "1h",
    "1W": "1wk",
    "1M": "1mo",
}


def _is_supported(code: str) -> bool:
    """Return whether *code* is a symbol this loader handles.

    Covers US/HK/India/Korea/Canada/Vietnam/UK/European equities plus Yahoo's own
    futures (``GC=F``), forex (``EURUSD=X``) and index (``^SPX``) symbol
    conventions, which the public chart endpoint serves verbatim (the code is
    used as-is in the request URL, no conversion) (#718). Supported UK ``.L``
    lines must declare GBP or GBp; GBp is normalized to GBP at fetch time
    (#1206).
    """
    upper = code.strip().upper()
    if _is_a_share(upper):
        return True
    if upper.startswith("^"):
        return True
    return upper.endswith(
        (
            ".US", ".HK", ".NS", ".BO", ".KS", ".KQ", ".TO", ".V", ".VN", ".BA",
            ".SA", ".L", ".T", ".TW", ".TWO", ".DE", ".PA", ".AS", ".MI",
            ".SW", ".WA", ".ST", "=F", "=X",
        )
    )


def _is_a_share(code: str) -> bool:
    """Recognize mainland A-share identities, excluding B shares and indices."""
    return bool(re.fullmatch(r"(?:6[0-9]{5}\.(?:SH|SS)|[03][0-9]{5}\.SZ)", code.upper()))


def _to_yahoo_interval(interval: str) -> str:
    """Map a project interval string to Yahoo's chart interval string.

    Args:
        interval: Backtest interval such as ``1D`` or ``1H``.

    Returns:
        Yahoo-compatible interval string (e.g. ``1d``).
    """
    normalized = str(interval or "1D").strip()
    if not normalized:
        return "1d"
    # Bare trailing ``m`` is minutes; do not uppercase into monthly ``1M`` → ``1mo``.
    if normalized.endswith("m") and not normalized.endswith("M"):
        return normalized.lower()
    return _INTERVAL_MAP.get(normalized.upper(), normalized.lower())


def _epoch_seconds(date_str: str) -> int:
    """Convert a ``YYYY-MM-DD`` date to UTC midnight epoch seconds.

    Computed from the parsed calendar date (not ``time.time()``) so the window
    is reproducible and independent of wall-clock fetch time.

    Args:
        date_str: Date string in ``YYYY-MM-DD`` form.

    Returns:
        Epoch seconds for that date's UTC midnight.
    """
    day = pd.Timestamp(date_str).normalize().date()
    moment = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc)
    return int(moment.timestamp())


def _hk_history(code, start_date, end_date):
    from backtest.engines._market_hooks import hk_counter_currency

    from src.data_gateway.calendars import schedule

    # The entire Hong Kong session falls within the same UTC date. Padding
    # this query can cross Yahoo's retention boundary even on a valid day.
    start = _epoch_seconds(start_date)
    stop = _epoch_seconds(end_date) + 86400
    prepared = schedule("hk_equity", start_date, end_date)
    sessions = prepared[2]
    rows = []
    page_seconds = 8 * 86400  # Yahoo chart request limit for 1m bars.
    for left in range(start, stop, page_seconds):
        right = min(stop, left + page_seconds)
        first = dt.datetime.fromtimestamp(left, dt.timezone.utc).date()
        last = dt.datetime.fromtimestamp(right - 1, dt.timezone.utc).date()
        if sessions.loc[str(first):str(last)].empty:
            continue
        page, currency = yahoo_client.get_chart(code, interval="1m", period1=left, period2=right)
        if currency != hk_counter_currency(code):
            raise ValueError("Unexpected Hong Kong quote currency")
        if not page or any(not left <= row["trade_date"] < right for row in page):
            raise ValueError("Missing or out-of-window Yahoo HK minute page")
        rows.extend(page)
    frame = _rows_to_frame(rows, start_date, end_date, "1m", code=code)
    if sessions.empty:
        return frame
    # Yahoo also returns a closing auction print after the scheduled close.
    # Keep it out of both continuous-session signals and next-open capacity.
    closes = sessions["close"].dt.tz_convert(prepared[1])
    local_close = dict(zip(sessions.index.date, closes))
    auction = [
        t for t in frame.index if t.date() in local_close
        and local_close[t.date()] <= t <= local_close[t.date()] + pd.Timedelta(minutes=10)
    ]
    excluded = frame.loc[auction]
    frame = frame.drop(index=auction)
    return _coverage(frame, "yahoo", start_date, end_date, excluded, prepared)


def _rows_to_frame(
    rows: List[dict],
    start_date: str,
    end_date: str,
    interval: str = "1D",
    *,
    code: Optional[str] = None,
    declared_timezone: Optional[str] = None,
) -> pd.DataFrame:
    """Build the OHLCV frame from chart rows, clipped to the inclusive window.

    For daily-and-coarser intervals the DatetimeIndex is normalized to midnight
    so the dates line up with every other loader's midnight-indexed daily bars
    (Yahoo stamps daily bars at the US market-open epoch, e.g. 14:30 UTC, which
    would otherwise break fallback merge/join/dedup). Minute/hour bars go
    through :func:`label_intraday_bars`: exchange-local, tz-aware bar opens,
    clipped to the window's local days.

    Args:
        rows: Ascending ``{trade_date(epoch s), open, high, low, close, volume}``
            dicts from :func:`yahoo_client.get_chart`.
        start_date: Inclusive window start (``YYYY-MM-DD``).
        end_date: Inclusive window end (``YYYY-MM-DD``).
        interval: Backtest interval such as ``1D`` or ``1H``; selects whether the
            index is normalized to midnight.
        code: Project symbol; required for intraday bars, whose zone it decides.
        declared_timezone: Exchange zone the chart meta declared, used when the
            symbol's market names none (a ``^`` index).

    Returns:
        DataFrame indexed by ``trade_date`` with float OHLCV columns: naive
        session dates for daily bars, an exchange-zone index for intraday ones;
        an empty frame when no row carries usable OHLC.

    Raises:
        ValueError: Intraday rows without a ``code``.
    """
    if not rows:
        return pd.DataFrame()

    intraday = is_intraday_interval(interval)
    if intraday and not code:
        raise ValueError("intraday Yahoo bars need the symbol whose exchange clock labels them")
    frame = pd.DataFrame(rows)
    index = pd.to_datetime(frame["trade_date"], unit="s", utc=True)
    if not intraday:
        index = index.dt.tz_convert(None).dt.normalize()
    frame = frame.drop(columns=["trade_date"])
    frame.index = pd.DatetimeIndex(index)
    frame.index.name = "trade_date"

    for column in _OHLCV_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA

    frame = frame.loc[:, list(_OHLCV_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    if not _hk_minutes(code, interval):
        frame["volume"] = frame["volume"].fillna(0.0)
    frame = frame.dropna(subset=["open", "high", "low", "close"])

    if intraday:
        frame = label_intraday_bars(
            frame.astype(float).sort_index(),
            source="yahoo",
            code=code,
            interval=interval,
            start_date=start_date,
            end_date=end_date,
            declared_timezone=declared_timezone,
        )
        return _hk_volume(frame) if _hk_minutes(code, interval) else frame
    lower = pd.Timestamp(start_date).normalize()
    upper = pd.Timestamp(end_date).normalize() + pd.Timedelta(days=1)
    frame = frame[(frame.index >= lower) & (frame.index < upper)]
    frame = frame.astype(float).sort_index()
    frame.attrs.update(timezone="UTC", timestamp_basis="session_date")
    return frame


def _market_names_zone(code: str) -> bool:
    """Return whether the exchange-zone table decides ``code``'s clock alone."""
    from src.data_gateway.calendars import exchange_timezone

    try:
        exchange_timezone(code)
    except ValueError:
        return False
    return True


@register
class DataLoader:
    """Yahoo Finance global-equity OHLCV loader (free, direct HTTP, no auth)."""

    name = "yahoo"
    markets = {
        "us_equity", "hk_equity", "india_equity", "kr_equity", "jp_equity", "ca_equity",
        "vietnam_equity", "uk_equity", "ar_equity", "br_equity", "a_share", "taiwan_equity",
        "europe_equity",
    }
    # Yahoo chart volume is single shares for US/HK equities
    # (HKUDS/Vibe-Trading#1062; HK verified 2026-08-11, 00700.HK ratio 1.00
    # vs tencent/eastmoney). Other equity markets stay undeclared.
    volume_units = {"us_equity": "shares", "hk_equity": "shares", "uk_equity": "shares", "a_share": "shares"}
    requires_auth = False

    def is_available(self) -> bool:
        """Always available — uses the throttled public HTTP client."""
        return True

    def __init__(self) -> None:
        """Initialize the loader (no credentials needed for public data)."""
        pass

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch OHLCV history keyed by the original project symbols.

        Args:
            codes: Project symbols such as ``AAPL.US``, ``00700.HK``,
                ``TD.TO``, and ``VIC.VN``.
            start_date: Inclusive start date (``YYYY-MM-DD``).
            end_date: Inclusive end date (``YYYY-MM-DD``).
            interval: Backtest interval such as ``1D`` or ``1H``.
            fields: Ignored; included for interface compatibility.

        Returns:
            Mapping of input symbol to a normalized OHLCV DataFrame. A symbol
            that fails or returns no data is omitted; one failure never aborts
            the batch.
        """
        del fields
        if not codes:
            return {}
        validate_date_range(start_date, end_date)

        self.fetch_errors = {}
        result: Dict[str, pd.DataFrame] = {}
        for code in codes:
            try:
                df = cached_loader_fetch(
                    source=self.name,
                    symbol=code,
                    timeframe=interval,
                    start_date=start_date,
                    end_date=end_date,
                    fields=_OHLCV_COLUMNS if _hk_minutes(code, interval) else None,
                    fetch=lambda code=code: self._fetch_one(
                        code, start_date, end_date, interval
                    ),
                )
                if df is not None and not df.empty:
                    # Aggregate after cache retrieval so older cached hourly
                    # bars also honor 4H requests. Match yfinance's binning.
                    if str(interval).strip().upper() == "4H":
                        attrs = dict(df.attrs)
                        df = df.resample("4h").agg(
                            {
                                "open": "first",
                                "high": "max",
                                "low": "min",
                                "close": "last",
                                "volume": "sum",
                            }
                        )
                        df = df.dropna(subset=["open", "high", "low", "close"])
                        df.index.name = "trade_date"
                        df.attrs = attrs
                    if not df.empty:
                        result[code] = df
            except Exception as exc:
                self.fetch_errors[code] = acquisition_error_kind(exc)
                logger.warning("yahoo failed for %s: %s", code, exc)
        return result

    def _fetch_one(
        self, code: str, start_date: str, end_date: str, interval: str
    ) -> Optional[pd.DataFrame]:
        """Fetch and normalize one symbol's chart, or ``None`` when unusable.

        Args:
            code: A single project symbol.
            start_date: Inclusive start date (``YYYY-MM-DD``).
            end_date: Inclusive end date (``YYYY-MM-DD``).
            interval: Backtest interval string.

        Returns:
            The OHLCV DataFrame for *code*, ``None`` if it is unsupported or
            Yahoo returns no usable bars.
        """
        if not _is_supported(code):
            return None

        if _hk_minutes(code, interval):
            return _hk_history(code, start_date, end_date)

        # period2 is exclusive on Yahoo; extend one day past end_date so the
        # final inclusive bar is fetched, then clip precisely in _rows_to_frame.
        # Intraday windows are exchange-local days, which can start or end
        # up to a day either side of the UTC day; fetch that margin too.
        margin = 86400 if is_intraday_interval(interval) else 0
        period1 = _epoch_seconds(start_date) - margin
        period2 = _epoch_seconds(end_date) + 86400 + margin

        # Only an instrument whose market names no exchange (a ``^`` index)
        # needs the zone the chart meta declares.
        meta: dict = {}
        extra = {"meta_out": meta} if margin and not _market_names_zone(code) else {}
        rows, currency = yahoo_client.get_chart(
            code,
            interval=_to_yahoo_interval(interval),
            period1=period1,
            period2=period2,
            **extra,
        )
        if _is_a_share(code) and currency != "CNY":
            raise ValueError("Mainland A-share quotes must declare CNY")
        frame = _rows_to_frame(
            rows, start_date, end_date, interval,
            code=code, declared_timezone=meta.get("exchange_timezone"),
        )
        frame = normalize_declared_quote_currency(frame, code, currency)
        return frame if not frame.empty else None
