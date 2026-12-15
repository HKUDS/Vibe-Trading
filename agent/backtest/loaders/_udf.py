"""Shared TradingView UDF history transport and candle normalization."""

import logging

import pandas as pd
import requests

from .base import cached_loader_fetch, label_intraday_bars, retry_with_budget, validate_ohlc

logger = logging.getLogger(__name__)
_OUTPUT_COLUMNS = ["open", "high", "low", "close", "volume"]


def _fetch_bars(loader, codes, start_date, end_date, interval, resolution, session, map_symbol):
    start_ts = int(pd.Timestamp(start_date).timestamp())
    end_ts = int((pd.Timestamp(end_date) + pd.Timedelta(days=1)).timestamp())

    result: dict[str, pd.DataFrame] = {}
    for code in codes:
        symbol = map_symbol(code)
        try:
            df = cached_loader_fetch(
                source=loader.name,
                symbol=symbol,
                timeframe=interval,
                start_date=start_date,
                end_date=end_date,
                fields=None,
                fetch=lambda symbol=symbol: loader._fetch_one(
                    session, symbol, resolution, start_ts, end_ts
                ),
            )
            df = label_intraday_bars(
                df, source=loader.name, code=code, interval=interval.strip(),
                start_date=start_date, end_date=end_date,
            )
            if df is not None and not df.empty:
                result[code] = df
        except Exception as exc:  # noqa: BLE001 — one bad symbol must not abort the batch
            logger.warning("%s failed for %s: %s", loader.name, symbol, exc)
    return result


def _request_page(session, url, params, *, timeout, deadline, label):
    def request():
        response = session.get(url, params=params, timeout=timeout)
        if response.status_code in {429, 500, 502, 503, 504}:
            raise requests.HTTPError(f"{label} HTTP {response.status_code}", response=response)
        response.raise_for_status()
        return response.json()

    return retry_with_budget(
        request, transient=(requests.RequestException, TimeoutError), deadline=deadline, label=label,
    )


def _candle_frame(data, times):
    return pd.DataFrame(
        {
            "trade_date": pd.to_datetime(times, unit="s"),
            "open": pd.to_numeric(data["o"], errors="coerce"),
            "high": pd.to_numeric(data["h"], errors="coerce"),
            "low": pd.to_numeric(data["l"], errors="coerce"),
            "close": pd.to_numeric(data["c"], errors="coerce"),
            "volume": pd.to_numeric(
                data.get("v") or [0.0] * len(times), errors="coerce"
            ),
        }
    )


def _merge_pages(frames, start_ts, end_ts, *, daily_zone=None):
    if not frames:
        return None

    df = pd.concat(frames).set_index("trade_date").sort_index()
    df = df[~df.index.duplicated(keep="last")]
    if daily_zone:
        # Daily bars open at Tehran midnight (20:30 UTC the day before);
        # label each with the Tehran date it covers.
        df.index = (
            df.index.tz_localize("UTC")
            .tz_convert(daily_zone)
            .tz_localize(None)
            .normalize()
            .rename("trade_date")
        )
    start_dt = pd.Timestamp(start_ts, unit="s")
    end_dt = pd.Timestamp(end_ts, unit="s")
    df = df[(df.index >= start_dt) & (df.index < end_dt)]
    df = df[_OUTPUT_COLUMNS].dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        return None
    df = validate_ohlc(df)
    return df.astype("float64") if not df.empty else None
