"""Shared checks for continuous Hong Kong one-minute equity bars."""


import json
from fractions import Fraction

import pandas as pd

from backtest.loaders.base import label_intraday_bars


def _hk_minutes(code, interval):
    return str(code).upper().endswith(".HK") and str(interval).strip() == "1m"


def _hk_volume(frame):
    # Never convert a missing share count into observed zero liquidity.
    volume = frame["volume"]
    if not (pd.api.types.is_integer_dtype(volume) or pd.api.types.is_float_dtype(volume)):
        raise ValueError("HK minute volume requires numeric share counts")
    if not ((volume >= 0) & (volume % 1 == 0)).fillna(False).all():
        raise ValueError("HK minute volume requires observed nonnegative whole shares")
    if frame.index.has_duplicates:
        raise ValueError("Duplicate HK minute timestamp")
    return frame


def _daily_shares(volume):
    # pandas can silently wrap an int64 group sum or round a large float
    # total before int() sees it. Each input is already a whole share count.
    return {str(day): sum(map(int, group)) for day, group in volume.groupby(volume.index.date)}


def _auction_data(raw):
    def unique_days(pairs):
        rows = dict(pairs)
        if len(rows) != len(pairs):
            raise ValueError("Duplicate HK auction date")
        return rows

    if not isinstance(raw, str):
        raise ValueError("Invalid HK auction metadata")
    return json.loads(raw, object_pairs_hook=unique_days)


def _reconcile_volume(frame, daily, *, daily_to_minute_ratio=None):
    """Compare completed sessions only. Never allocate residual shares to bars."""
    from src.data_gateway.calendars import validate

    if not isinstance(daily.index, pd.DatetimeIndex) or daily.index.hasnans:
        raise ValueError("Supply dated daily share counts")
    if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.hasnans or frame.index.tz is None:
        raise ValueError("Supply exchange-labelled minute timestamps")
    frame = frame.tz_convert("Asia/Hong_Kong")
    if daily.index.tz is not None:
        daily = daily.tz_convert("Asia/Hong_Kong")
    daily = daily.copy()
    daily.index = daily.index.normalize()
    _hk_volume(daily)
    _hk_volume(frame)
    continuous = _daily_shares(frame.volume)
    reference = _daily_shares(daily.volume)
    if not reference or set(continuous) != set(reference):
        raise ValueError("Daily and minute sessions differ")
    # A sliced frame retains its parent's attrs. Recheck actual timestamps,
    # including simultaneous gaps on both sides, before attributing any deficit.
    _, coverage = validate(
        [{"time": stamp} for stamp in frame.index], "hk_equity", min(reference), max(reference), "1m",
        {"timezone": "Asia/Hong_Kong", "timestamp_basis": "bar_open"},
    )
    if not coverage["coverage_verified"]:
        raise ValueError("Unverified HK minute grid")
    if daily_to_minute_ratio is not None:
        if set(daily_to_minute_ratio) != set(reference):
            raise ValueError("Supply a documented share ratio for every session")
        for day, ratio in daily_to_minute_ratio.items():
            if isinstance(ratio, bool) or not isinstance(ratio, (int, Fraction)) or ratio <= 0:
                raise ValueError("Use positive exact share ratios")
            scaled = reference[day] * ratio
            if scaled.denominator != 1:
                raise ValueError("Conversion does not give whole shares")
            reference[day] = int(scaled)
    excluded = frame.attrs.get("hk_excluded_volume")
    if excluded is None:
        raise ValueError("Missing HK auction metadata. Reload minute history.")
    auctions = _auction_data(excluded)
    if (not isinstance(auctions, dict) or not set(auctions) <= set(continuous)
            or any(type(v) is not int or v < 0 for v in auctions.values())):
        raise ValueError("Invalid HK auction metadata")
    points = frame.attrs.get("excluded_auction_points")
    if points is not None and (type(points) is not int or points < len(auctions) or bool(auctions) != bool(points)):
        raise ValueError("Inconsistent HK auction metadata")
    if "hk_auction_counts" in frame.attrs:
        counts = _auction_data(frame.attrs["hk_auction_counts"])
        if (not isinstance(counts, dict) or counts.keys() != auctions.keys()
                or any(type(v) is not int or v <= 0 for v in counts.values())
                or (points is not None and points != sum(counts.values()))):
            raise ValueError("Inconsistent HK auction metadata")
    return {
        day: dict(continuous=qty, excluded=auctions.get(day, 0), daily=reference[day],
                  residual=reference[day] - qty - auctions.get(day, 0))
        for day, qty in continuous.items()
    }


def _coverage(frame, source, start_date, end_date, excluded, prepared=None):
    from src.data_gateway.calendars import validate

    _, coverage = validate(frame.reset_index().to_dict("records"), "hk_equity", start_date, end_date,
                           "1m", dict(frame.attrs, source=source), prepared=prepared)
    # Keep observed auction volume separate from tradable capacity. The
    # calendar certifies timestamps only, never consolidated daily turnover.
    counts = {str(k): int(n) for k, n in excluded.groupby(excluded.index.date).size().items()}
    frame.attrs.update(coverage, excluded_auction_points=len(excluded),
                       hk_auction_counts=json.dumps(counts, sort_keys=True),
                       hk_excluded_volume=json.dumps(_daily_shares(excluded.volume), sort_keys=True))
    return frame


def _close_labelled(frame, source, code, start_date, end_date, prepared=None):
    """Drop only known auction labels before converting bar closes to opens."""
    from src.data_gateway.calendars import schedule

    if prepared is None:
        prepared = schedule("hk_equity", start_date, end_date)
    _hk_volume(frame)
    if frame.index.hasnans or frame[["open", "high", "low", "close"]].isna().any().any():
        raise ValueError("Incomplete HK minute price or timestamp")
    frame = frame.sort_index()
    sessions = prepared[2]
    auctions = sessions["open"].dt.tz_convert(prepared[1])
    if source == "tushare":
        # hk_mins also publishes the closing auction ten minutes after
        # the continuous session, including on scheduled half days.
        auctions = pd.concat([auctions, sessions["close"].dt.tz_convert(prepared[1]) + pd.Timedelta(minutes=10)])
    if frame.index.tz is None:
        auctions = auctions.dt.tz_localize(None)
    keep = ~frame.index.isin(auctions)
    normal = label_intraday_bars(frame[keep], source=source, code=code, interval="1m")
    return _coverage(normal, source, start_date, end_date, frame[~keep], prepared)
