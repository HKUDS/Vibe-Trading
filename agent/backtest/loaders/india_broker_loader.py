"""India broker data bridge: feed Zerodha / Shoonya / Dhan history into the backtest layer.

The Zerodha (Kite Connect), Shoonya (Finvasia) and Dhan connectors already
expose live-account market data via ``get_historical_bars`` (read path). This
loader adapts that envelope
into the standard OHLCV frame so a user's *broker* history can back the same
backtests as the public Yahoo feed — useful when matching a live account exactly
or pulling symbols Yahoo lacks.

It is an OPT-IN source (``requires_auth``): ``is_available`` is True only when a
broker SDK is importable AND a broker is configured, so it trails Yahoo/yfinance
in the ``india_equity`` fallback chain and never fires in CI / unconfigured runs.

Symbol convention: project ``RELIANCE.NS`` / ``500325.BO`` → broker ``RELIANCE``
and ``500325`` on ``NSE`` / ``BSE`` respectively. Dhan and Shoonya resolve equity
identifiers against public directories. Shoonya sends native symbols for daily
requests and exchange tokens for intraday requests, with explicit date bounds.

Limitation: Zerodha and Dhan endpoints return a bounded window of *recent* bars (period +
limit), not an arbitrary historical start. This loader sizes ``limit`` from the
interval (an NSE session holds 375 one-minute bars, 75 five-minute bars, ...)
and the window's weekdays, capped at ``_MAX_BARS``, and clips to
``[start_date, end_date]``. When the cap cannot reach the start, the loader
logs a warning naming the first date it got. For deep history prefer Yahoo.
"""

from __future__ import annotations

import logging
import math
from typing import Dict, List, Optional

import pandas as pd

from backtest.loaders.base import is_intraday_interval, label_intraday_bars, validate_date_range
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

_OUTPUT_COLUMNS = ["open", "high", "low", "close", "volume"]
# Project interval -> broker ``period`` token (both connectors share this set).
# ``1h``/``1d`` alias the project-style tokens; ``1m`` vs ``1M`` stays case-sensitive.
_PERIOD_MAP = {
    "1D": "1d",
    "1d": "1d",
    "1H": "1h",
    "1h": "1h",
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1m": "1m",
}
# Bars in one 09:15-15:30 IST NSE session (375 minutes) per broker period.
_BARS_PER_SESSION = {"1m": 375, "5m": 75, "15m": 25, "30m": 13, "1h": 7, "1d": 1}
# The connectors' own ceiling on one history request.
_MAX_BARS = 2000
# Floor so a short window still gets a little history before its start.
_MIN_BARS = 30


def _bar_limit(period: str, start_date: str, end_date: str) -> int:
    """Bars to request so ``[start_date, end_date]`` is covered at ``period``.

    Args:
        period: Broker period token from ``_PERIOD_MAP``.
        start_date: Window start, ``YYYY-MM-DD``.
        end_date: Window end, ``YYYY-MM-DD``.

    Returns:
        Weekdays in the window (plus today's, since the endpoint counts back
        from now) times the period's bars per session, within
        ``[_MIN_BARS, _MAX_BARS]``.
    """
    sessions = len(pd.bdate_range(start_date, max(pd.Timestamp(end_date), pd.Timestamp.now().normalize())))
    return min(max(math.ceil(sessions * _BARS_PER_SESSION[period]), _MIN_BARS), _MAX_BARS)


def _resolve_broker():
    """Return ``(broker_key, sdk_module)`` for the first available India broker.

    Prefers Zerodha, then Shoonya, then Dhan. Returns ``(None, None)`` when
    neither the SDK nor a config is present (a connector is "available" only
    when its SDK is importable AND its credentials are configured — see
    ``zerodha_available``). Import is deferred and defensive so a missing
    ``src.trading`` package or broker SDK simply means "unavailable", never a
    crash in the loader registry.
    """
    try:
        from src.trading.connectors.zerodha import sdk as zerodha_sdk

        if zerodha_sdk.zerodha_available():
            return "zerodha", zerodha_sdk
    except Exception as exc:  # noqa: BLE001 — optional dependency / config
        logger.debug("zerodha bridge unavailable: %s", exc)
    try:
        from src.trading.connectors.shoonya import sdk as shoonya_sdk

        if shoonya_sdk.shoonya_available():
            return "shoonya", shoonya_sdk
    except Exception as exc:  # noqa: BLE001 — optional dependency / config
        logger.debug("shoonya bridge unavailable: %s", exc)
    try:
        from src.trading.connectors.dhan import sdk as dhan_sdk

        if dhan_sdk.dhan_available():
            return "dhan", dhan_sdk
    except Exception as exc:  # noqa: BLE001
        logger.debug("dhan bridge unavailable: %s", exc)
    return None, None


def _exchange_for(code: str) -> str:
    """Map the project suffix to the broker exchange code (NSE / BSE)."""
    return "BSE" if code.strip().upper().endswith(".BO") else "NSE"


def _base_symbol(code: str) -> str:
    """Strip the ``.NS`` / ``.BO`` suffix, leaving the broker's bare symbol."""
    cleaned = code.strip()
    upper = cleaned.upper()
    if upper.endswith((".NS", ".BO")):
        return cleaned[:-3]
    return cleaned


def _bars_to_frame(
    bars: list[dict],
    start_date: str,
    end_date: str,
    *,
    code: str | None = None,
    interval: str = "1D",
    daily_zone: str | None = None,
) -> Optional[pd.DataFrame]:
    """Convert the broker ``bars`` list into a clipped OHLCV frame, or ``None``.

    Args:
        bars: Broker bar dicts with ``time`` and OHLCV keys.
        start_date: Inclusive window start.
        end_date: Inclusive window end.
        code: Project symbol; required for intraday bars.
        interval: Project interval the bars were requested at.
        daily_zone: Exchange timezone for daily epochs representing instants.

    Returns:
        Naive session dates for daily bars; for intraday bars an exchange-zone,
        tz-aware index of bar opens (:func:`label_intraday_bars`).
    """
    if not bars:
        return None
    frame = pd.DataFrame(bars)
    if "time" not in frame.columns:
        return None
    intraday = is_intraday_interval(interval)
    # ``time`` is epoch seconds (Zerodha / Dhan, or Shoonya ``ssboe``) or a
    # Shoonya ``dd-mm-yyyy HH:MM:SS`` IST string. Epoch seconds are instants.
    ts = pd.to_numeric(frame["time"], errors="coerce")
    if ts.notna().any():
        if not intraday and daily_zone:
            index = (pd.to_datetime(ts, unit="s", errors="coerce", utc=True)
                     .dt.tz_convert(daily_zone).dt.tz_localize(None).dt.normalize())
        else:
            index = pd.to_datetime(ts, unit="s", errors="coerce", utc=intraday)
    else:
        index = pd.to_datetime(frame["time"], format="%d-%m-%Y %H:%M:%S", errors="coerce")
        if index.isna().all():
            index = pd.to_datetime(frame["time"], errors="coerce")
    frame = frame.drop(columns=["time"])
    frame.index = pd.DatetimeIndex(index)
    if not intraday:
        frame.index = frame.index.tz_localize(None) if frame.index.tz is not None else frame.index
    frame.index.name = "trade_date"

    for col in _OUTPUT_COLUMNS:
        if col not in frame.columns:
            frame[col] = 0.0 if col == "volume" else pd.NA
    frame = frame[_OUTPUT_COLUMNS].apply(pd.to_numeric, errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"]).sort_index()
    frame = frame[frame.index.notna()]

    if intraday:
        frame = label_intraday_bars(
            frame.astype(float), source="india_broker", code=code, interval=interval,
            start_date=start_date, end_date=end_date,
        )
        return frame if not frame.empty else None
    lower = pd.Timestamp(start_date).normalize()
    upper = pd.Timestamp(end_date).normalize() + pd.Timedelta(days=1)
    frame = frame[(frame.index >= lower) & (frame.index < upper)]
    return frame.astype(float) if not frame.empty else None


@register
class DataLoader:
    """Zerodha / Shoonya / Dhan history adapter for the ``india_equity`` market."""

    name = "india_broker"
    markets = {"india_equity"}
    requires_auth = True

    def __init__(self) -> None:
        pass

    def is_available(self) -> bool:
        """True only when an India broker SDK is importable and configured."""
        broker, _ = _resolve_broker()
        return broker is not None

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch OHLCV history for ``codes`` from the configured India broker."""
        del fields
        if not codes:
            return {}
        validate_date_range(start_date, end_date)

        broker, sdk = _resolve_broker()
        if sdk is None:
            return {}

        period = _PERIOD_MAP.get(str(interval).strip())
        if period is None:
            # Do not silently substitute daily bars for an unsupported interval
            # (e.g. runner ``4H`` used to fall through to ``1d``).
            logger.warning(
                "india broker only supports %s; rejecting interval=%r",
                sorted(_PERIOD_MAP),
                interval,
            )
            return {}
        # Bars, not calendar days: a month of 5-minute bars is ~1,600 (#2504).
        limit = _bar_limit(period, start_date, end_date)

        result: Dict[str, pd.DataFrame] = {}
        if broker == "dhan":
            try:
                ids = sdk.resolve_equity_ids({(_exchange_for(c), _base_symbol(c).upper()) for c in codes})
            except Exception as exc:
                logger.warning("Dhan security master unavailable (%s)", type(exc).__name__)
                return {}
        if broker == "shoonya":
            listings = {}
            for venue in {_exchange_for(c) for c in codes}:
                tickers = {_base_symbol(c).upper() for c in codes if _exchange_for(c) == venue}
                try:
                    listings[venue] = sdk.resolve_equities(venue, tickers)
                except Exception as exc:
                    logger.warning("Shoonya %s directory unavailable (%s)", venue, type(exc).__name__)
        for code in codes:
            exchange, symbol = _exchange_for(code), _base_symbol(code)
            try:
                if broker == "dhan":
                    security_id = ids.get((exchange, symbol.upper()))
                    if not security_id:
                        logger.warning("No unique Dhan equity ID for %s on %s", symbol, exchange)
                        continue
                    envelope = sdk.get_historical_bars(
                        symbol, security_id=security_id, exchange_segment=f"{exchange}_EQ",
                        period=period, limit=limit,
                    )
                elif broker == "shoonya":
                    listing = listings.get(exchange, {}).get(symbol.upper())
                    if not listing:
                        logger.warning("No unique Shoonya listing for %s on %s", symbol, exchange)
                        continue
                    key = "native_symbol" if period == "1d" else "instrument_token"
                    envelope = sdk.get_historical_bars(
                        listing[key], exchange=exchange, period=period, limit=limit,
                        start_date=start_date, end_date=end_date,
                    )
                else:
                    envelope = sdk.get_historical_bars(symbol, exchange=exchange, period=period, limit=limit)
            except Exception as exc:  # noqa: BLE001
                logger.warning("%s bridge failed for %s: %s", broker, code, exc)
                continue

            if not isinstance(envelope, dict) or str(envelope.get("status", "")).lower() != "ok":
                continue
            bars = envelope.get("bars", [])
            frame = _bars_to_frame(
                bars, start_date, end_date, code=code, interval=interval,
                daily_zone="Asia/Kolkata" if broker in ("dhan", "shoonya") else None,
            )
            if frame is not None and not frame.empty:
                if limit == _MAX_BARS and isinstance(bars, list) and len(bars) >= _MAX_BARS:
                    first = frame.index[0]
                    if first.date() > pd.Timestamp(start_date).date():
                        logger.warning(
                            "%s bridge: %s %s history is capped at %d bars and starts %s, "
                            "after the requested %s; use Yahoo for the earlier bars",
                            broker, code, period, _MAX_BARS, first, start_date,
                        )
                result[code] = frame
        return result
