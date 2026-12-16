"""Shared checks for continuous Hong Kong one-minute equity bars."""


import pandas as pd

from backtest.loaders.base import label_intraday_bars


def _hk_minutes(code, interval):
    return str(code).upper().endswith(".HK") and str(interval).strip() == "1m"


def _hk_volume(frame):
    # Never convert a missing share count into observed zero liquidity.
    volume = frame["volume"]
    if not ((volume >= 0) & (volume % 1 == 0)).fillna(False).all():
        raise ValueError("HK minute volume requires observed nonnegative whole shares")
    if frame.index.has_duplicates:
        raise ValueError("Duplicate HK minute timestamp")
    return frame


def _coverage(frame, source, start_date, end_date, excluded, prepared=None):
    from src.data_gateway.calendars import validate

    _, coverage = validate(frame.reset_index().to_dict("records"), "hk_equity", start_date, end_date,
                           "1m", dict(frame.attrs, source=source), prepared=prepared)
    frame.attrs.update(coverage, excluded_auction_points=excluded)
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
    return _coverage(normal, source, start_date, end_date, int((~keep).sum()), prepared)
