"""Tests for yahoo_loader: symbol gating, epoch window, frame normalization.

All network access is mocked at the loader's ``yahoo_client.get_chart`` import
site, so no test ever reaches a live Yahoo endpoint.
"""
from __future__ import annotations

import datetime as dt
from unittest.mock import patch

import pandas as pd
import pytest

from backtest.loaders.yahoo_loader import (
    DataLoader,
    _epoch_seconds,
    _is_supported,
    _rows_to_frame,
    _to_yahoo_interval,
)
from backtest.loaders.base import is_intraday_interval
from tests.loader_contract import assert_loader_contract


def _epoch(date_str: str) -> int:
    """UTC-midnight epoch seconds for a date, used to build fake chart rows."""
    day = pd.Timestamp(date_str).date()
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp())


def _open_epoch(date_str: str) -> int:
    """Epoch seconds at 14:30 UTC (US market open) on *date_str*.

    Mirrors how Yahoo actually stamps daily bars: at the session open, not at
    midnight. Used to prove daily bars are normalized back to 00:00:00.
    """
    return _epoch(date_str) + 14 * 3600 + 30 * 60


def _row(date_str: str, open_, high, low, close, volume):
    return {
        "trade_date": _epoch(date_str),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _intraday_stamped_row(date_str: str, open_, high, low, close, volume):
    """A daily bar carrying Yahoo's real session-open epoch (14:30 UTC)."""
    row = _row(date_str, open_, high, low, close, volume)
    row["trade_date"] = _open_epoch(date_str)
    return row


class TestSymbolGating:
    """_is_supported accepts the equity suffixes served by Yahoo."""

    def test_accepts_us(self):
        assert _is_supported("AAPL.US") is True
        assert _is_supported("aapl.us") is True

    def test_accepts_hk(self):
        assert _is_supported("00700.HK") is True
        assert _is_supported("00700.hk") is True

    def test_accepts_india(self):
        assert _is_supported("RELIANCE.NS") is True
        assert _is_supported("reliance.ns") is True
        assert _is_supported("500325.BO") is True

    def test_accepts_canada(self):
        assert _is_supported("TD.TO") is True
        assert _is_supported("PNG.V") is True
        assert _is_supported("bbd-b.to") is True

    def test_rejects_others(self):
        assert _is_supported("900901.SH") is False
        assert _is_supported("BTC-USDT") is False
        assert _is_supported("") is False


class TestIntervalMap:
    """_to_yahoo_interval maps project intervals to Yahoo's strings."""

    def test_daily(self):
        assert _to_yahoo_interval("1D") == "1d"

    def test_hourly(self):
        assert _to_yahoo_interval("1H") == "1h"

    def test_four_hour_maps_like_yfinance(self):
        # Yahoo has no 4h interval; project 4H must not pass through as "4h".
        assert _to_yahoo_interval("4H") == "1h"

    def test_unknown_lowercased(self):
        assert _to_yahoo_interval("5m") == "5m"

    def test_one_minute_not_mapped_to_month(self):
        assert _to_yahoo_interval("1m") == "1m"
        assert _to_yahoo_interval("1M") == "1mo"
        assert _to_yahoo_interval("15m") == "15m"
        assert _to_yahoo_interval("30m") == "30m"

    def test_empty_defaults_daily(self):
        assert _to_yahoo_interval("") == "1d"


class TestIsIntradayInterval:
    """is_intraday_interval splits minute/hour from day/week/month."""

    def test_daily_is_not_intraday(self):
        assert is_intraday_interval("1D") is False
        assert is_intraday_interval("1d") is False

    def test_weekly_monthly_not_intraday(self):
        assert is_intraday_interval("1W") is False
        assert is_intraday_interval("1M") is False
        assert is_intraday_interval("1mo") is False

    def test_minute_and_hour_are_intraday(self):
        assert is_intraday_interval("1H") is True
        assert is_intraday_interval("5m") is True
        assert is_intraday_interval("15min") is True

    def test_empty_defaults_daily(self):
        assert is_intraday_interval("") is False


class TestDailyIndexNormalization:
    """Daily-and-coarser bars normalize to midnight; intraday keep their time.

    Regression for B1-yahoo-ts: Yahoo stamps daily bars at the US session-open
    epoch (14:30 UTC). Left unnormalized that intraday time broke fallback
    merge/join/dedup against other loaders' midnight-indexed daily bars.
    """

    def test_daily_bars_indexed_at_midnight(self):
        rows = [
            _intraday_stamped_row("2024-01-02", 10, 11, 9, 10.5, 1000),
            _intraday_stamped_row("2024-01-03", 10.5, 12, 10, 11.5, 2000),
        ]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31", "1D")
        assert len(df) == 2
        for ts in df.index:
            assert ts.hour == 0 and ts.minute == 0 and ts.second == 0
            assert ts == ts.normalize()

    def test_daily_index_matches_other_sources_date_index(self):
        rows = [
            _intraday_stamped_row("2024-01-02", 10, 11, 9, 10.5, 1000),
            _intraday_stamped_row("2024-01-03", 10.5, 12, 10, 11.5, 2000),
        ]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31", "1D")
        # A peer loader's midnight-indexed daily index for the same dates.
        expected = pd.DatetimeIndex(
            [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")],
            name="trade_date",
        )
        # Compare timestamps + name, not resolution units (s vs us).
        assert df.index.name == expected.name
        assert list(df.index) == list(expected)

    def test_intraday_bars_keep_their_timestamp(self):
        rows = [
            _intraday_stamped_row("2024-01-02", 10, 11, 9, 10.5, 1000),
        ]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31", "1H", code="AAPL.US")
        ts = df.index[0]
        # 14:30 UTC is the 09:30 New York open, labelled on that clock.
        assert ts == pd.Timestamp("2024-01-02 09:30", tz="America/New_York")

    def test_default_interval_normalizes_to_midnight(self):
        rows = [_intraday_stamped_row("2024-01-02", 10, 11, 9, 10.5, 1000)]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31")
        assert df.index[0] == pd.Timestamp("2024-01-02")


class TestEpochSeconds:
    """_epoch_seconds derives from the calendar date, not wall-clock time."""

    def test_matches_utc_midnight(self):
        assert _epoch_seconds("2024-01-02") == _epoch("2024-01-02")

    def test_is_deterministic(self):
        assert _epoch_seconds("2024-03-15") == _epoch_seconds("2024-03-15")


class TestRowsToFrame:
    """_rows_to_frame normalizes, clips to the inclusive window, drops bad bars."""

    def test_empty_rows(self):
        assert _rows_to_frame([], "2024-01-01", "2024-01-31").empty

    def test_basic_shape_and_dtypes(self):
        rows = [
            _row("2024-01-02", 10, 11, 9, 10.5, 1000),
            _row("2024-01-03", 10.5, 12, 10, 11.5, 2000),
        ]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31")
        assert list(df.columns) == ["open", "high", "low", "close", "volume"]
        assert df.index.name == "trade_date"
        assert_loader_contract(df, context="canonical frame")
        assert isinstance(df.index, pd.DatetimeIndex)
        assert df.index.tz is None
        assert all(str(df[col].dtype) == "float64" for col in df.columns)
        assert df.index.is_monotonic_increasing
        assert len(df) == 2

    def test_clips_to_inclusive_window(self):
        rows = [
            _row("2023-12-31", 1, 1, 1, 1, 1),  # before start
            _row("2024-01-05", 2, 2, 2, 2, 2),  # inside
            _row("2024-01-31", 3, 3, 3, 3, 3),  # inclusive end retained
            _row("2024-02-01", 4, 4, 4, 4, 4),  # after end
        ]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31")
        dates = [ts.strftime("%Y-%m-%d") for ts in df.index]
        assert dates == ["2024-01-05", "2024-01-31"]

    def test_drops_bars_with_null_ohlc(self):
        rows = [
            _row("2024-01-02", 10, 11, 9, 10.5, 1000),
            _row("2024-01-03", None, 12, 10, 11.5, 2000),  # null open -> dropped
        ]
        df = _rows_to_frame(rows, "2024-01-01", "2024-01-31")
        assert len(df) == 1
        assert df.index[0].strftime("%Y-%m-%d") == "2024-01-02"


class TestFetch:
    """fetch dispatches per symbol, mocks get_chart, isolates failures."""

    def test_fetch_us_symbol(self):
        rows = [
            _row("2024-01-02", 10, 11, 9, 10.5, 1000),
            _row("2024-01-03", 10.5, 12, 10, 11.5, 2000),
        ]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "USD"),
        ) as mock_chart:
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert "AAPL.US" in out
        assert len(out["AAPL.US"]) == 2
        # Symbol passes through to the client unchanged (client maps it).
        assert mock_chart.call_args.args[0] == "AAPL.US"
        # period1/period2 derived from the dates; period2 is exclusive (+1 day).
        # The start reaches a day further back for exchanges ahead of UTC. The end
        # must not: Yahoo would fold the extra session into the last weekly bar.
        kwargs = mock_chart.call_args.kwargs
        assert kwargs["period1"] == _epoch("2024-01-01") - 86400
        assert kwargs["period2"] == _epoch("2024-01-31") + 86400
        assert kwargs["interval"] == "1d"

    def test_fetch_preserves_provider_quote_currency(self):
        rows = [_row("2024-01-02", 10, 11, 9, 10.5, 1000)]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "ARS"),
        ):
            out = DataLoader().fetch(["GGAL.BA"], "2024-01-01", "2024-01-31")
        assert out["GGAL.BA"].attrs["quote_currency"] == "ARS"

    def test_fetch_leaves_missing_quote_currency_absent(self):
        rows = [_row("2024-01-02", 10, 11, 9, 10.5, 1000)]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, ""),
        ):
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert "quote_currency" not in out["AAPL.US"].attrs

    def test_fetch_india_symbol(self):
        rows = [
            _row("2024-01-02", 10, 11, 9, 10.5, 1000),
            _row("2024-01-03", 10.5, 12, 10, 11.5, 2000),
        ]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "INR"),
        ) as mock_chart:
            out = DataLoader().fetch(["RELIANCE.NS"], "2024-01-01", "2024-01-31")
        assert "RELIANCE.NS" in out
        assert len(out["RELIANCE.NS"]) == 2
        # NSE symbol passes through to the client verbatim (Yahoo keeps .NS).
        assert mock_chart.call_args.args[0] == "RELIANCE.NS"

    def test_non_us_hk_india_symbol_skipped(self):
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart"
        ) as mock_chart:
            out = DataLoader().fetch(["900901.SH"], "2024-01-01", "2024-01-31")
        assert out == {}
        mock_chart.assert_not_called()

    def test_gbp_pence_meta_scales_ohlc_to_gbp(self):
        # LSE prices arrive in pence ("GBp") from Yahoo's chart meta; the
        # loader must normalize ÷100 so 117p becomes £1.17.
        rows = [
            _row("2024-01-02", 117, 118, 116, 117.5, 1000),
        ]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "GBp"),
        ) as mock_chart:
            out = DataLoader().fetch(["VOD.L"], "2024-01-01", "2024-01-31")
        assert "VOD.L" in out
        frame = out["VOD.L"]
        assert frame["open"].iloc[0] == 1.17
        assert frame["high"].iloc[0] == 1.18
        assert frame["low"].iloc[0] == 1.16
        assert frame["close"].iloc[0] == 1.175
        # Volume is untouched.
        assert frame["volume"].iloc[0] == 1000
        assert frame.attrs == {
            "quote_currency": "GBP",
            "currency_conversion": "GBp→GBP (÷100)",
            "timestamp_basis": "session_date",
            "timezone": "UTC",
        }
        assert mock_chart.call_args.args[0] == "VOD.L"

    def test_gbp_quoted_lse_line_passes_unscaled(self):
        rows = [_row("2024-01-02", 107.0, 108.0, 106.0, 107.8, 1000)]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "GBP"),
        ):
            out = DataLoader().fetch(["VUSA.L"], "2024-01-01", "2024-01-31")

        frame = out["VUSA.L"]
        assert frame["close"].iloc[0] == 107.8
        assert frame.attrs == {
            "quote_currency": "GBP",
            "currency_conversion": "none",
            "timestamp_basis": "session_date",
            "timezone": "UTC",
        }

    def test_usd_quoted_lse_line_is_omitted(self):
        rows = [_row("2024-01-02", 146.0, 147.0, 145.0, 146.4, 1000)]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "USD"),
        ):
            out = DataLoader().fetch(["VUSD.L"], "2024-01-01", "2024-01-31")

        assert out == {}

    def test_lse_line_with_missing_currency_is_omitted(self):
        rows = [_row("2024-01-02", 117.0, 118.0, 116.0, 117.5, 1000)]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, ""),
        ):
            out = DataLoader().fetch(["VOD.L"], "2024-01-01", "2024-01-31")

        assert out == {}

    def test_non_gbp_currency_meta_left_untouched(self):
        rows = [
            _row("2024-01-02", 10, 11, 9, 10.5, 1000),
        ]
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=(rows, "USD"),
        ):
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert out["AAPL.US"]["close"].iloc[0] == 10.5

    def test_uk_symbols_are_supported(self):
        assert _is_supported("VOD.L")
        assert _is_supported("BARC.L")
        # Irish ISE is out of scope; .IL must not be claimed.
        assert not _is_supported("DCC.IL")
        assert not _is_supported("200002.SZ")
        good_rows = [_row("2024-01-02", 10, 11, 9, 10.5, 1000)]

        def fake_chart(symbol, **_kwargs):
            if symbol == "BAD.US":
                raise ValueError("yahoo chart error")
            return good_rows, "USD"

        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            side_effect=fake_chart,
        ):
            out = DataLoader().fetch(
                ["BAD.US", "GOOD.US"], "2024-01-01", "2024-01-31"
            )
        assert "BAD.US" not in out
        assert "GOOD.US" in out

    def test_empty_codes_short_circuits(self):
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart"
        ) as mock_chart:
            assert DataLoader().fetch([], "2024-01-01", "2024-01-31") == {}
        mock_chart.assert_not_called()

    def test_no_data_symbol_omitted(self):
        with patch(
            "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
            return_value=([], ""),
        ):
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert out == {}


class TestLoaderMetadata:
    """Static loader attributes match the registry contract."""

    def test_name_and_markets(self):
        loader = DataLoader()
        assert loader.name == "yahoo"
        assert loader.markets == {
            "us_equity", "hk_equity", "india_equity", "kr_equity", "jp_equity", "ca_equity",
            "vietnam_equity", "uk_equity", "ar_equity", "br_equity", "a_share", "taiwan_equity",
            "europe_equity",
        }
        assert loader.requires_auth is False
        assert loader.is_available() is True


@pytest.mark.parametrize(
    ("symbol", "declared", "admitted"),
    [
        ("GGAL.BA", "ARS", True),
        ("GGALD.BA", "USD", False),  # BYMA's dollar line for Galicia
        ("GGALD.BA", "", False),
        ("DLR.TO", "CAD", True),
        ("DLR-U.TO", "USD", False),  # the TSX's US-dollar unit of the same fund
    ],
)
def test_fetch_admits_a_line_only_in_its_markets_currency(
    symbol: str, declared: str, admitted: bool
) -> None:
    """ar_equity is one ARS pool and ca_equity one CAD pool; both venues list USD lines."""
    rows = [_row("2024-01-02", 4.1, 4.3, 4.0, 4.2, 1000)]
    with patch(
        "backtest.loaders.yahoo_loader.yahoo_client.get_chart",
        return_value=(rows, declared),
    ):
        out = DataLoader().fetch([symbol], "2024-01-01", "2024-01-31")
    assert (symbol in out) is admitted
    if admitted:
        assert out[symbol].attrs["quote_currency"] == declared


@pytest.mark.parametrize("symbol", ["601398.SH", "601398.SS", "000001.SZ", "688001.SH", "300750.SZ"])
@pytest.mark.parametrize("currency", ["CNY", "USD", ""])
def test_mainland_currency_and_original_identity(symbol, currency):
    rows = [_row("2024-01-02", 4.1, 4.3, 4.0, 4.2, 1000)]
    with patch("backtest.loaders.yahoo_loader.yahoo_client.get_chart", return_value=(rows, currency)):
        out = DataLoader().fetch([symbol], "2024-01-01", "2024-01-31")
    assert (symbol in out) is (currency == "CNY")
    if out:
        assert out[symbol].attrs["quote_currency"] == "CNY"
        assert DataLoader.volume_units["a_share"] == "shares"


def test_intraday_normalization_declares_exchange_bar_open():
    frame = _rows_to_frame(
        [_intraday_stamped_row("2026-11-12", 10, 11, 9, 10, 100)],
        "2026-11-12", "2026-11-12", interval="1m", code="AAPL.US",
    )
    assert frame.index[0] == pd.Timestamp("2026-11-12 09:30", tz="America/New_York")
    assert frame.attrs == {"timezone": "America/New_York", "timestamp_basis": "bar_open"}


def test_intraday_normalization_needs_the_symbol():
    with pytest.raises(ValueError, match="symbol"):
        _rows_to_frame(
            [_intraday_stamped_row("2026-11-12", 10, 11, 9, 10, 100)],
            "2026-11-12", "2026-11-12", interval="1m",
        )


def test_hk_minute_history_pages_and_verifies_exchange_grid(monkeypatch):
    from backtest.loaders import yahoo_client, yfinance_loader

    calls = []
    day = 86400

    def fetch(code, interval, period1, period2):
        calls.append((period1, period2))
        assert interval == "1m" and period2 - period1 <= 8 * day
        rows = []
        for t in range(period1, period2, day):
            if pd.Timestamp(t, unit="s").weekday() >= 5:
                continue
            for minute in [*range(90, 240), *range(300, 480), 488]:
                rows.append(dict(trade_date=t + minute * 60, open=1, high=1, low=1, close=1,
                                 volume=0 if minute == 90 else 500))
        return rows, "HKD"

    monkeypatch.setenv("VIBE_TRADING_DATA_CACHE", "0")
    monkeypatch.setattr(yahoo_client, "get_chart", fetch)
    args = (["00700.HK"], "2026-11-17", "2026-11-25")
    for loader in (DataLoader(), yfinance_loader.DataLoader()):
        calls.clear()
        frame = loader.fetch(*args, interval="1m")["00700.HK"]
        assert len(calls) == 2 and calls[0][1] == calls[1][0]
        assert len(frame) == 7 * 330 and frame.volume.eq(0).sum() == 7
        assert frame.attrs["coverage_verified"] and frame.attrs["excluded_auction_points"] == 7
        assert str(frame.index.tz) == "Asia/Hong_Kong"

    def corrupt(*a, **kw):
        rows, currency = fetch(*a, **kw)
        if kw["period1"] == _epoch("2026-11-25"):
            rows.pop(30)
        return rows, currency

    monkeypatch.setattr(yahoo_client, "get_chart", corrupt)
    with pytest.raises(ValueError, match="missing=1"):
        DataLoader()._fetch_one("0700.HK", args[1], args[2], "1m")


@pytest.mark.parametrize("bad", [None, -1, float("inf"), 1.2, "bad"])
def test_hk_missing_volume_is_not_zero(bad):
    stamp = _epoch("2026-11-17") + 90 * 60
    row = dict(trade_date=stamp, open=3, high=4, low=2, close=4, volume=bad)
    with pytest.raises(ValueError, match="whole shares"):
        _rows_to_frame([row], "2026-11-17", "2026-11-17", "1m", code="0700.HK")
