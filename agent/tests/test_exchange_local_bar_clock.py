"""Intraday bars are labelled at their open on the exchange's own clock.

Owner decision 2026-12-11 (supersedes the naive-UTC labels of 518a94e4e):
every intraday frame a loader returns carries a tz-aware index in the
exchange's IANA zone, each label the bar's OPEN; a source that labels bars at
their end is shifted at the loader boundary by ``label_intraday_bars``; a
source with no declared clock fails loudly. Daily bars stay naive session
dates. Every provider response here is synthetic and offline; the label
shapes mirror the live probes recorded in ``calendars.json``.
"""

from __future__ import annotations

import inspect
import io
import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from backtest.loaders import _udf, base, eastmoney_client, registry, yahoo_loader
from backtest.loaders.base import label_intraday_bars
from backtest.loaders.eastmoney_loader import DataLoader as EastmoneyLoader
from backtest.loaders.yahoo_loader import DataLoader as YahooLoader
from src.data_gateway.calendars import (
    exchange_timezone,
    intraday_source_clock,
)

SHANGHAI = "Asia/Shanghai"
NEW_YORK = "America/New_York"


def _frame(index, closes=None) -> pd.DataFrame:
    closes = np.arange(len(index), dtype=float) + 100.0 if closes is None else np.asarray(closes, float)
    return pd.DataFrame(
        {"open": closes, "high": closes + 0.5, "low": closes - 0.5, "close": closes, "volume": 1_000.0},
        index=pd.DatetimeIndex(index, name="trade_date"),
    )


def _a_share_session(day: str, minutes: int) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """Bar opens and bar ends of one Shanghai session at ``minutes`` per bar."""
    step = f"{minutes}min"
    opens = pd.date_range(f"{day} 09:30", f"{day} 11:30", freq=step, inclusive="left").append(
        pd.date_range(f"{day} 13:00", f"{day} 15:00", freq=step, inclusive="left")
    )
    return opens.tz_localize(SHANGHAI), opens + pd.Timedelta(minutes=minutes)


# --- the clock table --------------------------------------------------------


def test_every_registered_loader_declares_its_intraday_clock():
    registry._ensure_registered()
    policy = Path(__file__).resolve().parents[1] / "src/data_gateway/calendars.json"
    assert set(registry.LOADER_REGISTRY) == set(json.loads(policy.read_text(encoding="utf-8"))["intraday_sources"])


def test_every_intraday_loader_labels_through_the_shared_helper():
    registry._ensure_registered()
    udf_codes = {"nobitex": "BTCIRT", "wallex": "BTCTMN"}
    for name, cls in registry.LOADER_REGISTRY.items():
        try:
            intraday_source_clock(name)
        except ValueError:
            continue  # declared daily-only
        if name == "baostock":
            continue  # its intraday rows come from the history adapter, checked below
        # These loaders delegate to a module outside their class hierarchy.
        if name in udf_codes:
            code = udf_codes[name]
            frame = _frame(["2026-01-05 13:10"])
            with (
                patch.object(_udf, "cached_loader_fetch", return_value=frame),
                patch.object(_udf, "label_intraday_bars", wraps=label_intraday_bars) as label,
            ):
                bars = cls().fetch([code], "2026-01-05", "2026-01-06", interval="1m")
            label.assert_called_once_with(
                frame, source=name, code=code, interval="1m",
                start_date="2026-01-05", end_date="2026-01-06",
            )
            assert bars[code].index[0] == pd.Timestamp("2026-01-05 13:10", tz="UTC")
            continue
        source = "".join(
            inspect.getsource(sys.modules[klass.__module__])
            for klass in cls.__mro__ if klass.__module__.startswith("backtest.")
        )
        assert "label_intraday_bars" in source, f"{name} serves intraday bars without the shared clock"
    from src.data_gateway import history_source

    assert "label_intraday_bars" in inspect.getsource(history_source)


@pytest.mark.parametrize("source", ["no_such_source", "tencent", "akshare"])
def test_an_undeclared_or_daily_only_source_fails_loudly_for_intraday(source):
    frame = _frame(pd.date_range("2026-01-05 09:30", periods=2, freq="5min"))
    with pytest.raises(ValueError):
        label_intraday_bars(frame, source=source, code="600519.SH", interval="5m")


def test_daily_bars_are_left_as_session_dates():
    frame = _frame(pd.date_range("2026-01-05", periods=3, freq="B"))
    assert label_intraday_bars(frame, source="no_such_source", code="600519.SH", interval="1D") is frame


@pytest.mark.parametrize(
    ("code", "zone"),
    [
        ("600519.SH", SHANGHAI), ("0700.HK", "Asia/Hong_Kong"), ("AAPL.US", NEW_YORK),
        ("RELIANCE.NS", "Asia/Kolkata"), ("005930.KS", "Asia/Seoul"), ("VOD.L", "Europe/London"),
        ("SAP.DE", "Europe/Berlin"), ("VOLV-B.ST", "Europe/Stockholm"),
        ("BTC-USDT", "UTC"), ("BTCIRT", "UTC"), ("local:AAPL.US", NEW_YORK),
    ],
)
def test_exchange_zone_table(code, zone):
    assert exchange_timezone(code) == zone


def test_a_symbol_no_market_names_uses_the_zone_its_source_declares():
    with pytest.raises(ValueError):
        exchange_timezone("^GSPC")
    assert exchange_timezone("^GSPC", declared=NEW_YORK) == NEW_YORK


# --- the shared helper ------------------------------------------------------


def test_bar_end_minutes_become_bar_opens_across_the_lunch_break():
    opens, ends = _a_share_session("2026-01-05", 1)
    labelled = label_intraday_bars(_frame(ends), source="eastmoney", code="600519.SH", interval="1m")
    assert labelled.index.equals(pd.DatetimeIndex(opens, name="trade_date"))
    assert labelled.index[0] == pd.Timestamp("2026-01-05 09:30", tz=SHANGHAI)
    assert labelled.index[120] == pd.Timestamp("2026-01-05 13:00", tz=SHANGHAI)
    assert labelled.attrs == {"timezone": SHANGHAI, "timestamp_basis": "bar_open"}


@pytest.mark.parametrize(
    ("code", "ends", "opens"),
    [
        # Eastmoney 60m as probed live: a bar never spans the lunch break.
        ("600519.SH", ["10:30", "11:30", "14:00", "15:00"], ["09:30", "10:30", "13:00", "14:00"]),
        ("0700.HK", ["10:30", "11:30", "13:30", "14:30", "15:30", "16:00"],
         ["09:30", "10:30", "12:30", "13:30", "14:30", "15:30"]),
    ],
)
def test_partial_hourly_bars_open_where_the_previous_one_closed(code, ends, opens):
    day = "2026-01-05"
    frame = _frame([f"{day} {t}" for t in ends])
    labelled = label_intraday_bars(frame, source="eastmoney", code=code, interval="1H")
    zone = exchange_timezone(code)
    assert list(labelled.index) == [pd.Timestamp(f"{day} {t}", tz=zone) for t in opens]


@pytest.mark.parametrize(("day", "first_end"), [("2026-01-05", "22:35"), ("2026-07-06", "21:35")])
def test_eastmoney_beijing_labels_of_a_us_session_land_on_one_new_york_day(day, first_end):
    """Probed: 105.AAPL 5m ends run 22:35..05:00 Beijing in winter."""
    start = pd.Timestamp(f"{day} {first_end}")
    ends = pd.date_range(start, periods=78, freq="5min")
    frame = _frame(ends)
    labelled = label_intraday_bars(
        frame, source="eastmoney", code="AAPL.US", interval="5m", start_date=day, end_date=day,
    )
    assert len(labelled) == 78
    assert labelled.index[0] == pd.Timestamp(f"{day} 09:30", tz=NEW_YORK)
    assert labelled.index[-1] == pd.Timestamp(f"{day} 15:55", tz=NEW_YORK)


def test_an_offset_bearing_label_keeps_its_instant():
    instants = pd.date_range("2026-01-05 14:30", periods=3, freq="5min", tz="UTC")
    labelled = label_intraday_bars(_frame(instants), source="yahoo", code="AAPL.US", interval="5m")
    assert labelled.index.equals(pd.DatetimeIndex(instants.tz_convert(NEW_YORK), name="trade_date"))


def test_a_date_window_is_the_exchanges_local_days():
    instants = pd.date_range("2026-01-04 23:00", "2026-01-06 01:00", freq="1h", tz="UTC")
    labelled = label_intraday_bars(
        _frame(instants), source="okx", code="BTC-USDT", interval="1H",
        start_date="2026-01-05", end_date="2026-01-05",
    )
    assert labelled.index[0] == pd.Timestamp("2026-01-05 00:00", tz="UTC")
    assert labelled.index[-1] == pd.Timestamp("2026-01-05 23:00", tz="UTC")


@pytest.mark.parametrize(
    ("source", "code", "native", "interval", "expected"),
    [
        # Tushare stk_mins (probed in paper_trade/data_5m.py T1): Beijing bar ends.
        ("tushare", "600519.SH", "2026-01-05 09:35", "5m", pd.Timestamp("2026-01-05 09:30", tz=SHANGHAI)),
        # Futu: exchange wall time, bar end (from docs).
        ("futu", "00700.HK", "2026-01-05 09:31", "1m", pd.Timestamp("2026-01-05 09:30", tz="Asia/Hong_Kong")),
        ("futu", "AAPL.US", "2026-01-05 09:31", "1m", pd.Timestamp("2026-01-05 09:30", tz=NEW_YORK)),
        # UTC bar opens.
        ("longbridge", "AAPL.US", "2026-01-05 14:30", "5m", pd.Timestamp("2026-01-05 09:30", tz=NEW_YORK)),
        ("okx", "BTC-USDT", "2026-01-05 13:10", "5m", pd.Timestamp("2026-01-05 13:10", tz="UTC")),
        ("binance", "BTC-USDT", "2026-01-05 13:10", "5m", pd.Timestamp("2026-01-05 13:10", tz="UTC")),
        ("ccxt", "ETH-USDT", "2026-01-05 13:10", "5m", pd.Timestamp("2026-01-05 13:10", tz="UTC")),
        ("nobitex", "BTCIRT", "2026-01-05 13:10", "5m", pd.Timestamp("2026-01-05 13:10", tz="UTC")),
        ("wallex", "BTCTMN", "2026-01-05 13:10", "5m", pd.Timestamp("2026-01-05 13:10", tz="UTC")),
        ("mt5", "EURUSD", "2026-01-05 13:10", "5m", pd.Timestamp("2026-01-05 13:10", tz="UTC")),
        ("local", "AAPL.US", "2026-01-05 14:30", "5m", pd.Timestamp("2026-01-05 09:30", tz=NEW_YORK)),
        # Shoonya strings are IST wall time; epochs are converted before.
        ("india_broker", "RELIANCE.NS", "2026-01-05 09:15", "5m", pd.Timestamp("2026-01-05 09:15", tz="Asia/Kolkata")),
        # BaoStock history rows (history_source.py): Beijing bar ends.
        ("baostock", "600519.SH", "2026-01-05 09:35", "5m", pd.Timestamp("2026-01-05 09:30", tz=SHANGHAI)),
    ],
)
def test_each_declared_source_clock(source, code, native, interval, expected):
    frame = _frame([native])
    labelled = label_intraday_bars(frame, source=source, code=code, interval=interval)
    assert labelled.index[0] == expected
    assert str(labelled.index.tz) == str(expected.tz)
    assert labelled.attrs["timestamp_basis"] == "bar_open"


# --- loaders end to end -----------------------------------------------------


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(base, "loader_cache_enabled", lambda: False)
    kline: dict[str, list[dict]] = {}
    chart: dict[str, pd.DataFrame] = {}
    secids = {"AAPL.US": "105.AAPL"}

    def fetch_kline(secid, *, klt, fqt=1, beg="0", end="20500101"):
        return list(kline.get(secid, []))

    def resolve(symbol):
        # A US ticker resolves through Eastmoney's search; the rest are pure.
        return secids.get(symbol) or _ORIGINAL_RESOLVE(symbol)

    def get_chart(code, *, interval, period1, period2, **_):
        frame = chart.get(code)
        if frame is None:
            return [], None
        rows = [
            {"trade_date": int(ts.timestamp()), **{k: float(v) for k, v in row.items()}}
            for ts, row in frame.iterrows()
        ]
        return rows, "CNY" if code.endswith(".SH") else "USD"

    monkeypatch.setattr(eastmoney_client, "fetch_kline", fetch_kline)
    monkeypatch.setattr(eastmoney_client, "resolve_secid", resolve)
    monkeypatch.setattr(yahoo_loader.yahoo_client, "get_chart", get_chart)
    return kline, chart


_ORIGINAL_RESOLVE = eastmoney_client.resolve_secid


def _kline_rows(ends, closes) -> list[dict]:
    return [
        {"trade_date": ts.strftime("%Y-%m-%d %H:%M"), "open": c, "high": c + 0.5, "low": c - 0.5,
         "close": c, "volume": 1_000.0}
        for ts, c in zip(ends, closes)
    ]


def test_eastmoney_a_share_minutes_arrive_as_shanghai_bar_opens(offline):
    kline, _ = offline
    opens, ends = _a_share_session("2026-01-05", 1)
    kline["1.600519"] = _kline_rows(ends, np.arange(len(ends)) + 100.0)

    frame = EastmoneyLoader().fetch(["600519.SH"], "2026-01-05", "2026-01-05", interval="1m")["600519.SH"]

    assert str(frame.index.tz) == SHANGHAI
    assert frame.index.equals(pd.DatetimeIndex(opens, name="trade_date"))
    assert frame.attrs["timestamp_basis"] == "bar_open"


def test_yahoo_and_eastmoney_label_one_a_share_bar_with_one_instant(offline):
    """A-share 5m bars from both sources line up bar for bar."""
    kline, chart = offline
    opens, ends = _a_share_session("2026-01-05", 5)
    closes = np.linspace(100, 110, len(opens))
    kline["1.600519"] = _kline_rows(ends, closes)
    chart["600519.SH"] = _frame(opens.tz_convert("UTC"), closes)

    from_em = EastmoneyLoader().fetch(["600519.SH"], "2026-01-05", "2026-01-05", interval="5m")["600519.SH"]
    from_yahoo = YahooLoader().fetch(["600519.SH"], "2026-01-05", "2026-01-05", interval="5m")["600519.SH"]

    assert from_em.index.equals(from_yahoo.index)
    assert str(from_yahoo.index.tz) == SHANGHAI
    np.testing.assert_allclose(from_em["close"].to_numpy(), from_yahoo["close"].to_numpy())


def test_eastmoney_us_minutes_cross_beijing_midnight_into_one_new_york_day(offline):
    kline, _ = offline
    ends = pd.date_range("2026-01-05 22:35", periods=78, freq="5min")
    kline["105.AAPL"] = _kline_rows(ends, np.arange(78) + 100.0)

    frame = EastmoneyLoader().fetch(["AAPL.US"], "2026-01-05", "2026-01-05", interval="5m")["AAPL.US"]

    assert frame.index[0] == pd.Timestamp("2026-01-05 09:30", tz=NEW_YORK)
    assert frame.index[-1] == pd.Timestamp("2026-01-05 15:55", tz=NEW_YORK)


def test_cache_round_trip_keeps_the_exchange_zone(offline, monkeypatch, tmp_path):
    kline, _ = offline
    monkeypatch.setattr(base, "loader_cache_enabled", lambda: True)
    monkeypatch.setattr(base, "loader_cache_root", lambda: tmp_path)
    opens, ends = _a_share_session("2025-03-03", 5)
    kline["1.600519"] = _kline_rows(ends, np.arange(len(ends)) + 100.0)

    cold = EastmoneyLoader().fetch(["600519.SH"], "2025-03-03", "2025-03-03", interval="5m")["600519.SH"]
    kline.clear()
    warm = EastmoneyLoader().fetch(["600519.SH"], "2025-03-03", "2025-03-03", interval="5m")["600519.SH"]

    assert list(tmp_path.rglob("*.parquet")), "exercise the real cache"
    pd.testing.assert_index_equal(warm.index, cold.index)
    assert str(warm.index.tz) == SHANGHAI
    assert warm.attrs["timezone"] == SHANGHAI
    assert warm.attrs["timestamp_basis"] == "bar_open"


def test_bars_csv_export_keeps_the_offset(offline, tmp_path):
    from src.data_gateway.bar_artifact import export_bars_csv
    from src.market_data import fetch_market_data

    kline, _ = offline
    _, ends = _a_share_session("2026-01-05", 5)
    kline["1.600519"] = _kline_rows(ends, np.arange(len(ends)) + 100.0)
    payload = fetch_market_data(
        codes=["600519.SH"], start_date="2026-01-05", end_date="2026-01-05", source="eastmoney",
        interval="5m", max_rows=0, loader_resolver=lambda name: EastmoneyLoader, include_provenance=True,
    )
    payload = json.loads(json.dumps(payload, default=str))
    rows = payload["600519.SH"]["data"] if isinstance(payload["600519.SH"], dict) else payload["600519.SH"]
    assert rows[0]["trade_date"] == "2026-01-05T09:30:00+08:00"

    folder = tmp_path / "artifact"
    folder.mkdir()
    receipt = export_bars_csv(payload, folder, tmp_path)
    exported = pd.read_csv(io.StringIO(Path(receipt["path"]).read_text()))
    assert exported["trade_date"].iloc[0] == "2026-01-05T09:30:00+08:00"
    assert exported["timezone"].iloc[0] == SHANGHAI
    assert exported["timestamp_basis"].iloc[0] == "bar_open"
    assert pd.to_datetime(exported["trade_date"]).tolist() == list(
        pd.DatetimeIndex(pd.to_datetime(exported["trade_date"])).tz_convert(SHANGHAI)
    )


# --- engines ----------------------------------------------------------------


def test_us_and_a_share_composite_aligns_on_instants():
    from backtest.engines.base import _align

    a_share = _frame(pd.date_range("2026-01-05 09:30", periods=3, freq="1h", tz=SHANGHAI))
    us = _frame(pd.date_range("2026-01-05 09:30", periods=3, freq="1h", tz=NEW_YORK))
    data_map = {"600519.SH": a_share, "AAPL.US": us}
    signals = {code: pd.Series(1.0, index=frame.index) for code, frame in data_map.items()}

    dates, *_ = _align(data_map, signals, list(data_map))

    assert str(dates.tz) == "UTC"
    assert len(dates) == 6
    assert set(dates) == set(a_share.index) | set(us.index)
    # 09:30 Shanghai is 01:30 UTC; 09:30 New York is 14:30 UTC the same date.
    assert dates[0] == pd.Timestamp("2026-01-05 01:30", tz="UTC")
    assert dates[3] == pd.Timestamp("2026-01-05 14:30", tz="UTC")


def test_composite_run_writes_offset_labels(tmp_path):
    """A running composite across two clocks (US + A-share is refused by the
    composite's one-currency guard, so this pairs New York with UTC crypto)."""
    from backtest.engines.composite import CompositeEngine

    codes = ["BTC-USDT", "AAPL.US"]
    data_map = {
        "BTC-USDT": _frame(pd.date_range("2026-01-05 13:30", periods=4, freq="1h", tz="UTC")),
        "AAPL.US": _frame(pd.date_range("2026-01-05 09:30", periods=4, freq="1h", tz=NEW_YORK)),
    }
    config = {"codes": codes, "interval": "1H", "start_date": "2026-01-05", "end_date": "2026-01-05",
              "initial_cash": 1_000_000.0, "source": "local"}

    class _Loader:
        name = "local"

        def fetch(self, *args, **kwargs):
            return {code: frame.copy() for code, frame in data_map.items()}

    class _Hold:
        def generate(self, frames):
            return {code: pd.Series(0.5, index=frame.index) for code, frame in frames.items()}

    CompositeEngine(config, codes).run_backtest(config, _Loader(), _Hold(), tmp_path)

    equity = pd.read_csv(tmp_path / "artifacts" / "equity.csv")
    # 13:30..16:30 UTC and 14:30..17:30 UTC share three instants: 5 bars.
    assert equity["timestamp"].tolist() == [
        f"2026-01-05T{hour}:30:00+00:00" for hour in (13, 14, 15, 16, 17)
    ]
    new_york = pd.read_csv(tmp_path / "artifacts" / "ohlcv_AAPL.US.csv")
    assert new_york.iloc[0, 0] == "2026-01-05T09:30:00-05:00"


def test_runner_a_share_intraday_backtest_writes_shanghai_times(offline, monkeypatch, tmp_path):
    """End to end: eastmoney bar ends in, Shanghai bar opens in every artifact."""
    from backtest import runner

    from backtest.loaders import yfinance_loader

    kline, _ = offline
    rows, index_opens = [], []
    for day in ("2026-01-05", "2026-01-06"):
        opens, ends = _a_share_session(day, 5)
        rows += _kline_rows(ends, np.linspace(100, 104, len(ends)))
        index_opens.append(opens)
    kline["1.600519"] = rows
    # The declared benchmark comes from yfinance (a network source's snapshot
    # has no inner loader), which serves Shanghai-aware bar opens.
    csi300 = _frame(index_opens[0].append(index_opens[1]), np.linspace(4000, 4080, 96))
    seen = []

    def download(tickers, start_date, end_date, interval):
        seen.append(tickers)
        return csi300.rename(columns=str.capitalize)

    monkeypatch.setattr(yfinance_loader, "_download_history", download)
    run_dir = tmp_path / "run"
    (run_dir / "code").mkdir(parents=True)
    (run_dir / "config.json").write_text(json.dumps({
        "source": "eastmoney", "codes": ["600519.SH"], "interval": "5m",
        "start_date": "2026-01-05", "end_date": "2026-01-06", "initial_cash": 1_000_000,
        "benchmark": "000300.SH",
    }))
    (run_dir / "code" / "signal_engine.py").write_text(
        "class SignalEngine:\n"
        "    def generate(self, data_map):\n"
        "        out = {}\n"
        "        for code, bars in data_map.items():\n"
        "            signal = bars['close'] * 0\n"
        "            signal.iloc[2:60] = 1.0\n"
        "            out[code] = signal\n"
        "        return out\n"
    )
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))

    runner.main(run_dir)

    card = json.loads((run_dir / "run_card.json").read_text())
    # A yfinance benchmark beside an eastmoney strategy lines up bar for bar.
    assert seen
    assert card["metrics"]["benchmark_ticker"] == "000300.SH"
    assert card["metrics"]["benchmark_return"] == pytest.approx(0.02)
    equity = pd.read_csv(run_dir / "artifacts" / "equity.csv")
    assert equity["timestamp"].iloc[0] == "2026-01-05T09:30:00+08:00"
    assert equity["timestamp"].iloc[-1] == "2026-01-06T14:55:00+08:00"
    assert equity["timestamp"].str.endswith("+08:00").all()
    trades = pd.read_csv(run_dir / "artifacts" / "trades.csv")
    assert len(trades)
    assert trades["timestamp"].str.endswith("+08:00").all()
    stamps = pd.to_datetime(trades["timestamp"])
    assert all(stamp.tzinfo is not None for stamp in stamps)
    assert stamps.iloc[0] == pd.Timestamp("2026-01-05 09:45", tz=SHANGHAI)


# --- consumers of loader frames ----------------------------------------------


def test_paper_trade_5m_leg_keeps_its_measured_bar_end_contract():
    """The 5m paper engine reads Tushare's bar ENDS (data_5m.py T1)."""
    from src.paper.matching.data_5m import _canonical_intraday_frame

    opens, ends = _a_share_session("2026-01-05", 5)
    served = label_intraday_bars(_frame(ends.tz_localize(None)), source="tushare", code="600519.SH", interval="5m")
    assert served.index[0] == opens[0]
    canonical = _canonical_intraday_frame(served)
    assert canonical.index.tz is None
    assert canonical.index.equals(pd.DatetimeIndex(ends.tz_localize(None), name="bar_time"))
    # A stub frame with no declared basis is already the bar-end wall clock.
    legacy = _canonical_intraday_frame(_frame(ends.tz_localize(None)))
    assert legacy.index.equals(canonical.index)


def test_chart_rows_carry_the_offset_for_intraday_and_dates_for_daily():
    from src.ui_services import _flatten_data_map, build_trade_markers, chart_time

    assert chart_time("2026-01-05T09:30:00+08:00") == "2026-01-05T09:30:00+08:00"
    assert chart_time(pd.Timestamp("2026-01-05 09:30", tz=SHANGHAI)) == "2026-01-05T09:30:00+08:00"
    assert chart_time("2026-01-05") == "2026-01-05"
    assert chart_time("2026-01-05 09:30:00") == "2026-01-05"  # a legacy naive label stays a date
    assert chart_time(None) is None

    intraday = _frame(pd.date_range("2026-01-04 14:55", periods=2, freq="5min", tz=SHANGHAI).append(
        pd.date_range("2026-01-05 09:30", periods=2, freq="5min", tz=SHANGHAI)))
    daily = _frame(pd.date_range("2026-01-02", periods=3, freq="B"))
    rows = _flatten_data_map({"600519.SH": intraday, "AAPL.US": daily}, "2026-01-05")
    by_code = {}
    for row in rows:
        by_code.setdefault(row["code"], []).append(row["time"])
    assert by_code["600519.SH"] == ["2026-01-05T09:30:00+08:00", "2026-01-05T09:35:00+08:00"]
    assert by_code["AAPL.US"] == ["2026-01-05", "2026-01-06"]

    markers = build_trade_markers([
        {"code": "600519.SH", "side": "buy", "timestamp": "2026-01-05T09:45:00+08:00", "price": 1, "qty": 1},
        {"code": "AAPL.US", "side": "sell", "timestamp": "2026-01-05", "price": 1, "qty": 1},
    ])
    assert [marker["time"] for marker in markers] == ["2026-01-05T09:45:00+08:00", "2026-01-05"]
    # A composite run records trades on its UTC union; the marker takes the
    # label of the symbol's own bar at that instant.
    union = build_trade_markers(
        [{"code": "600519.SH", "side": "buy", "timestamp": "2026-01-05T01:35:00+00:00", "price": 1, "qty": 1}],
        price_rows=rows,
    )
    assert union[0]["time"] == "2026-01-05T09:35:00+08:00"
