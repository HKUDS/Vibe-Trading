"""Intraday bars from Yahoo and yfinance carry one clock (#2539, #2551, #2552).

The yfinance loader used to strip its New York zone and keep wall time while
Yahoo labelled UTC, so a run that took one symbol (or the benchmark) from each
source joined labels belonging to different instants. Both now label every
intraday bar at its open on the exchange's own clock (a New York-aware index
for US equities; owner decision 2026-12-11, superseding the naive-UTC labels
these tests pinned before). Every network call is replaced by a synthetic
provider response; the loaders' own normalization runs unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backtest.loaders import base, yahoo_loader, yfinance_loader
from backtest.loaders.yahoo_loader import DataLoader as YahooLoader
from backtest.loaders.yfinance_loader import DataLoader as YfinanceLoader

NEW_YORK = "America/New_York"


def _bars(index: pd.DatetimeIndex, opens, closes) -> pd.DataFrame:
    opens = np.asarray(opens, dtype=float)
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            "open": opens,
            "high": np.maximum(opens, closes),
            "low": np.minimum(opens, closes),
            "close": closes,
            "volume": 1_000.0,
        },
        index=index,
    )


@pytest.fixture
def providers(monkeypatch):
    """Serve each symbol from exactly one synthetic provider.

    Yahoo receives epoch seconds; yfinance receives a New York-aware index,
    which is what each real endpoint returns for US equities.
    """
    monkeypatch.setattr(base, "loader_cache_enabled", lambda: False)
    yahoo: dict[str, pd.DataFrame] = {}
    yf: dict[str, pd.DataFrame] = {}

    def get_chart(code, *, interval, period1, period2, **_):
        frame = yahoo.get(code)
        if frame is None:
            return [], None
        rows = [
            {"trade_date": int(ts.timestamp()), **{k: float(v) for k, v in row.items()}}
            for ts, row in frame.iterrows()
        ]
        return rows, "USD"

    def download(tickers, start_date, end_date, interval):
        symbol = tickers[0] if isinstance(tickers, list) else tickers
        frame = yf.get(symbol)
        if frame is None:
            return pd.DataFrame()
        return frame.rename(columns=str.capitalize)

    monkeypatch.setattr(yahoo_loader.yahoo_client, "get_chart", get_chart)
    monkeypatch.setattr(yfinance_loader, "_download_history", download)
    return yahoo, yf


@pytest.mark.parametrize("day", ["2026-01-05", "2026-07-06"])
def test_both_sources_label_one_hourly_bar_with_one_local_open(providers, day):
    yahoo, yf = providers
    index = pd.date_range(f"{day} 09:30", periods=7, freq="1h", tz=NEW_YORK)
    bars = _bars(index, range(100, 107), range(101, 108))
    yahoo["AAPL.US"] = bars
    yf["AAPL"] = bars

    from_yahoo = YahooLoader().fetch(["AAPL.US"], day, day, interval="1H")["AAPL.US"]
    from_yf = YfinanceLoader().fetch(["AAPL.US"], day, day, interval="1H")["AAPL.US"]

    expected = pd.DatetimeIndex(index, name="trade_date")
    pd.testing.assert_index_equal(from_yf.index, expected)
    pd.testing.assert_frame_equal(from_yf, from_yahoo, check_freq=False)
    assert from_yf.attrs["timezone"] == from_yahoo.attrs["timezone"] == NEW_YORK
    assert from_yf.attrs["timestamp_basis"] == "bar_open"


def test_four_hour_buckets_match_across_sources(providers):
    yahoo, yf = providers
    index = pd.date_range("2026-01-05 09:30", periods=7, freq="1h", tz=NEW_YORK)
    bars = _bars(index, range(100, 107), range(101, 108))
    yahoo["SPY.US"] = bars
    yf["SPY"] = bars

    from_yahoo = YahooLoader().fetch(["SPY.US"], "2026-01-05", "2026-01-05", interval="4H")["SPY.US"]
    from_yf = YfinanceLoader().fetch(["SPY.US"], "2026-01-05", "2026-01-05", interval="4H")["SPY.US"]

    pd.testing.assert_frame_equal(from_yf, from_yahoo, check_freq=False)


def test_daily_bars_keep_the_exchange_session_date(providers):
    _, yf = providers
    index = pd.date_range("2026-01-05", periods=3, freq="B", tz=NEW_YORK)
    yf["AAPL"] = _bars(index, [100, 101, 102], [101, 102, 103])

    frame = YfinanceLoader().fetch(["AAPL.US"], "2026-01-05", "2026-01-07", interval="1D")["AAPL.US"]

    assert list(frame.index) == list(pd.date_range("2026-01-05", periods=3, freq="B"))
    assert frame.attrs["timezone"] == NEW_YORK
    assert frame.attrs["timestamp_basis"] == "session_date"


def test_cached_intraday_frame_keeps_its_clock(providers, monkeypatch, tmp_path):
    _, yf = providers
    monkeypatch.setattr(base, "loader_cache_enabled", lambda: True)
    monkeypatch.setattr(base, "loader_cache_root", lambda: tmp_path)
    index = pd.date_range("2025-03-03 09:30", periods=3, freq="5min", tz=NEW_YORK)
    yf["AAPL"] = _bars(index, [100, 101, 102], [101, 102, 103])

    cold = YfinanceLoader().fetch(["AAPL.US"], "2025-03-03", "2025-03-03", interval="5m")["AAPL.US"]
    yf.clear()
    warm = YfinanceLoader().fetch(["AAPL.US"], "2025-03-03", "2025-03-03", interval="5m")["AAPL.US"]

    pd.testing.assert_index_equal(warm.index, cold.index)
    assert str(warm.index.tz) == NEW_YORK
    assert warm.attrs["timezone"] == NEW_YORK
    assert warm.attrs["timestamp_basis"] == "bar_open"


def test_auto_benchmark_from_yfinance_lines_up_with_yahoo_strategy_bars(providers):
    """#2551: SPY bought at 100 and marked at 107 returns 7%, not 1.9%."""
    from backtest.benchmark import resolve_benchmark

    yahoo, yf = providers
    index = pd.date_range("2026-01-05 09:30", periods=7, freq="1h", tz=NEW_YORK)
    yahoo["AAPL.US"] = _bars(index, [100.0] * 7, [100.0] * 6 + [102.5])
    yf["SPY"] = _bars(index, range(100, 107), range(101, 108))
    strategy = YahooLoader().fetch(["AAPL.US"], "2026-01-05", "2026-01-05", interval="1H")["AAPL.US"]

    result = resolve_benchmark(
        ["AAPL.US"], "auto", "2026-01-05", "2026-01-05", interval="1H", explicit="SPY", loader=None,
    )

    assert result is not None
    equity = result.normalized_equity_over(strategy.index)
    assert equity is not None
    assert equity.iloc[-1] - 1 == pytest.approx(0.07)


def test_auto_fallback_fills_both_symbols_at_one_open(providers, monkeypatch, tmp_path: Path):
    """#2552: AAPL from Yahoo and MSFT from yfinance trade on the same bars."""
    from backtest import runner
    from backtest.engines.global_equity import GlobalEquityEngine
    from backtest.loaders import registry

    yahoo, yf = providers
    registry._ensure_registered()
    monkeypatch.setattr(runner, "resolve_loader", lambda market: YahooLoader())
    monkeypatch.setattr(runner, "FALLBACK_CHAINS", {"us_equity": ["yahoo", "yfinance"]})
    index = pd.date_range("2026-01-05 09:30", periods=7, freq="1h", tz=NEW_YORK)
    yahoo["AAPL.US"] = _bars(index, [100.0] * 7, [100.0] * 6 + [120.0])
    yf["MSFT"] = _bars(index, [100.0] * 7, [100.0] * 6 + [90.0])
    config = {
        "codes": ["AAPL.US", "MSFT.US"],
        "start_date": "2026-01-05",
        "end_date": "2026-01-05",
        "interval": "1H",
        "source": "auto",
        "initial_cash": 10_000.0,
        "slippage_us": 0.0,
    }
    data_map = runner._fetch_auto(config["codes"], config, "1H")
    assert config["_actual_sources"] == ["yahoo", "yfinance"]

    class _Loader:
        def fetch(self, *args, **kwargs):
            return {code: frame.copy() for code, frame in data_map.items()}

    class _Hold:
        def generate(self, frames):
            return {code: pd.Series(1.0, index=frame.index) for code, frame in frames.items()}

    engine = GlobalEquityEngine(config, market="us")
    engine.run_backtest(config, _Loader(), _Hold(), tmp_path)

    equity = pd.read_csv(tmp_path / "artifacts" / "equity.csv")
    assert len(equity) == 7
    entries = {trade.symbol: (trade.entry_time, trade.size) for trade in engine.trades}
    assert set(entries) == {"AAPL.US", "MSFT.US"}
    assert len(set(entries.values())) == 1
    assert entries["AAPL.US"][1] == pytest.approx(50)
    assert equity["equity"].iloc[-1] == pytest.approx(10_500.0, rel=1e-3)


def test_risk_xray_basket_across_sources_measures_one_sample(providers):
    """#2539: identical AAPL/MSFT paths keep 155 returns and correlation 1."""
    from src.market_data import fetch_market_data
    from src.tools.portfolio_risk_tool import PortfolioRiskXrayTool

    yahoo, yf = providers
    index = pd.date_range("2025-03-03 09:30", periods=78, freq="5min", tz=NEW_YORK).append(
        pd.date_range("2025-03-04 09:30", periods=78, freq="5min", tz=NEW_YORK)
    )
    rng = np.random.default_rng(0)
    closes = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, len(index))))
    bars = _bars(index, closes, closes)
    yahoo["AAPL.US"] = bars
    yf["MSFT"] = bars
    loaders = {"yahoo": YahooLoader, "yfinance": YfinanceLoader}

    def fetch(**kwargs):
        return fetch_market_data(
            **kwargs,
            loader_resolver=loaders.__getitem__,
            fallback_chain_provider=lambda market: ["yahoo", "yfinance"],
        )

    result = json.loads(
        PortfolioRiskXrayTool(data_fetcher=fetch).execute(
            symbols=["AAPL.US", "MSFT.US"], interval="5m",
            start_date="2025-03-03", end_date="2025-03-04",
        )
    )

    assert result["status"] == "ok", result
    data = result["data"]
    assert data["inputs"]["return_observations"] == 155
    # One shared exchange clock: labels are New York times with their offset.
    assert data["inputs"]["first_date"] == "2025-03-03T09:30:00-05:00"
    assert data["inputs"]["last_date"] == "2025-03-04T15:55:00-05:00"
    assert data["correlation"]["max_pair"]["corr"] == pytest.approx(1.0)
