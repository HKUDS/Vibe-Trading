"""Tests for yfinance interval mapping (month vs minute case)."""

from __future__ import annotations

from backtest.loaders.yfinance_loader import _to_yfinance_interval


def test_month_token_maps_to_1mo_not_1m() -> None:
    assert _to_yfinance_interval("1M") == "1mo"
    assert _to_yfinance_interval("1m") == "1m"


def test_week_token_maps_to_1wk() -> None:
    assert _to_yfinance_interval("1W") == "1wk"


def test_daily_and_hour_unchanged() -> None:
    assert _to_yfinance_interval("1D") == "1d"
    assert _to_yfinance_interval("1H") == "1h"
    assert _to_yfinance_interval("4H") == "1h"


def test_normalization_labels_intraday_bars_on_the_exchange_clock() -> None:
    import pandas as pd
    import pytest
    from backtest.loaders.yfinance_loader import _normalize_frame

    frame = pd.DataFrame(
        {"Open": [10], "High": [11], "Low": [9], "Close": [10], "Volume": [100]},
        index=pd.DatetimeIndex(["2026-11-12 09:30"], tz="America/New_York"),
    )
    minute = _normalize_frame(frame, "1m", code="AAPL")
    assert str(minute.index.tz) == "America/New_York"
    assert minute.index[0] == pd.Timestamp("2026-11-12 09:30", tz="America/New_York")
    assert minute.attrs["timezone"] == "America/New_York"
    assert minute.attrs["timestamp_basis"] == "bar_open"
    month = _normalize_frame(frame, "1M")
    assert month.index.tz is None
    assert month.attrs["timezone"] == "America/New_York"
    assert month.attrs["timestamp_basis"] == "session_date"
    # yfinance names its exchange; a naive frame is that exchange's wall time.
    naive = _normalize_frame(frame.tz_localize(None), "1m", code="AAPL")
    assert naive.index.equals(minute.index)
    with pytest.raises(ValueError, match="symbol"):
        _normalize_frame(frame, "1m")


def test_hk_ticker_aliases_and_absent_minute_volume():
    import pandas as pd
    import pytest
    from backtest.loaders.yfinance_loader import _normalize_frame, _to_yfinance_symbol

    assert _to_yfinance_symbol("00700.HK") == _to_yfinance_symbol("700.HK") == "0700.HK"
    assert _to_yfinance_symbol("80011.HK") == "80011.HK"
    frame = pd.DataFrame(
        {"Open": [10], "High": [11], "Low": [9], "Close": [10]},
        index=pd.DatetimeIndex(["2026-11-17 09:30"], tz="Asia/Hong_Kong"),
    )
    with pytest.raises(ValueError, match="whole shares"):
        _normalize_frame(frame, "1m", code="00700.HK")
    frame["Volume"] = 0
    assert _normalize_frame(frame, "1m", code="00700.HK").volume.iloc[0] == 0
