"""Backtest fallback decides which symbols were served after bar preparation."""

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import json
from types import SimpleNamespace

import pandas as pd
import pytest

from backtest import progress, runner
from backtest.loaders import sina_loader, yahoo_client
from backtest.loaders.base import NoAvailableSourceError


def _bar(date, close):
    return {"d": date, "o": "20", "h": "24", "l": "19", "c": str(close), "v": "100"}


@pytest.fixture
def chart_feeds(monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_DATA_CACHE", "0")
    monkeypatch.setitem(runner.FALLBACK_CHAINS, "us_equity", ["yahoo", "sina"])
    dates = ["2026-01-05", "2026-01-06", "2026-01-12"]
    timestamps = [int(pd.Timestamp(date, tz="UTC").timestamp()) for date in dates]
    calls = []
    bars = []

    def chart(url, *, params, **kwargs):
        symbol = url.rsplit("/", 1)[-1]
        calls.append(("yahoo", symbol, params["interval"]))
        highs = {"AAPL": [9, 12, 13], "AMD": [9, 12, 13], "MSFT": [9, 9, 9]}[symbol]
        quote = {
            "open": [10, 10, 11],
            "high": highs,
            "low": [9, 9, 10],
            "close": [10, 11, 12],
            "volume": [100, 100, 100],
        }
        return {
            "chart": {
                "result": [
                    {
                        "meta": {"currency": "USD"},
                        "timestamp": timestamps,
                        "indicators": {"quote": [quote]},
                    }
                ]
            }
        }

    def sina(url, *, params, **kwargs):
        calls.append(("sina", params["symbol"]))
        return SimpleNamespace(status_code=200, text=f"var x=({json.dumps(bars)});", raise_for_status=lambda: None)

    monkeypatch.setattr(yahoo_client, "throttled_get_json", chart)
    monkeypatch.setattr(sina_loader, "throttled_get", sina)
    return dates, bars, calls


@pytest.mark.parametrize("source", ["auto", "yahoo"])
@pytest.mark.parametrize("interval", ["1D", "1W"])
def test_retries_only_the_symbol_with_no_valid_bars(source, interval, chart_feeds):
    dates, bars, calls = chart_feeds
    bars.extend(_bar(date, close) for date, close in zip(dates, [21, 22, 23]))

    result = runner.fetch_data_map(
        {
            "source": source,
            "codes": ["AAPL.US", "MSFT.US"],
            "interval": interval,
            "start_date": dates[0],
            "end_date": dates[-1],
        }, roots=FileRoots.from_config(get_env_config().api)
    )

    assert calls == [("yahoo", "AAPL", "1d"), ("yahoo", "MSFT", "1d"), ("sina", "MSFT")]
    assert result.effective_sources == (["sina", "yahoo"] if source == "auto" else ["yahoo", "sina"])
    assert result.data_map["AAPL.US"]["close"].tolist() == [11, 12]
    backup = result.data_map["MSFT.US"]
    expected_dates = dates if interval == "1D" else dates[1:]
    assert backup.index.strftime("%Y-%m-%d").tolist() == expected_dates
    assert backup["close"].tolist() == ([21, 22, 23] if interval == "1D" else [22, 23])
    assert backup["volume"].tolist() == ([100, 100, 100] if interval == "1D" else [200, 100])


@pytest.mark.parametrize("source", ["auto", "yahoo"])
def test_a_fallback_with_no_valid_bars_does_not_complete_the_basket(source, chart_feeds):
    dates, bars, calls = chart_feeds
    bars.append({"d": dates[0], "o": "20", "h": "19", "l": "18", "c": "20", "v": "100"})

    with pytest.raises(NoAvailableSourceError, match=r"missing symbols: .*MSFT\.US"):
        runner.fetch_data_map(
            {
                "source": source,
                "codes": ["MSFT.US"],
                "start_date": dates[0],
                "end_date": dates[-1],
            }, roots=FileRoots.from_config(get_env_config().api)
        )

    assert calls == [("yahoo", "MSFT", "1d"), ("sina", "MSFT")]


def test_backtest_uses_the_fallback_bars_and_reports_their_source(monkeypatch, tmp_path, chart_feeds):
    dates, bars, _ = chart_feeds
    bars.extend(_bar(date, close) for date, close in zip(dates, [21, 22, 23]))
    run_dir = tmp_path / "run"
    (run_dir / "code").mkdir(parents=True)
    (run_dir / "config.json").write_text(
        json.dumps(
            {
                "source": "auto",
                "codes": ["AAPL.US", "MSFT.US"],
                "interval": "1W",
                "start_date": dates[0],
                "end_date": dates[-1],
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "code" / "signal_engine.py").write_text(
        "class SignalEngine:\n"
        "    def generate(self, data_map):\n"
        "        return {code: bars['close'] * 0 for code, bars in data_map.items()}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))

    runner.main(run_dir)

    card = json.loads((run_dir / "run_card.json").read_text(encoding="utf-8"))
    assert card["metrics"]["benchmark_label"] == "equal-weight basket of 2 symbols"
    assert card["metrics"]["benchmark_return"] == pytest.approx(0.175)
    assert card["data_sources"] == ["sina", "yahoo"]


@pytest.mark.parametrize("source", ["auto", "yahoo"])
def test_live_progress_counts_prepared_symbols_and_reports_switch_before_fetch(
    source, monkeypatch, tmp_path, chart_feeds
):
    dates, bars, _ = chart_feeds
    bars.extend(_bar(date, 21) for date in dates)
    codes = ["AAPL.US", "AMD.US", "MSFT.US"]
    (tmp_path / "config.json").write_text(json.dumps({
        "source": source, "codes": codes, "interval": "1W", "start_date": dates[0], "end_date": dates[-1]
    }))
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "signal_engine.py").write_text(
        "class SignalEngine:\n    def generate(self, data_map):\n"
        "        return {code: bars.close * 0 for code, bars in data_map.items()}\n"
    )
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    token = "b" * 32
    channel = progress.channel_path(tmp_path, token)
    replacement_request = sina_loader.throttled_get
    switch = {"stage": "fallback", "symbol": "MSFT.US", "previous": "yahoo", "replacement": "sina"}

    def replacement(*args, **kwargs):
        assert json.loads(channel.read_bytes().splitlines()[-1]) == switch
        return replacement_request(*args, **kwargs)

    monkeypatch.setattr(sina_loader, "throttled_get", replacement)
    runner.main(tmp_path, token)
    assert [json.loads(line) for line in channel.read_bytes().splitlines()] == [
        {"stage": "fetch", "symbol": "", "current": 0, "total": 3},
        {"stage": "fetch", "symbol": codes[0], "current": 1, "total": 3},
        {"stage": "fetch", "symbol": codes[1], "current": 2, "total": 3},
        switch,
        {"stage": "fetch", "symbol": codes[2], "current": 3, "total": 3},
        {"stage": "simulate", "engine_market": "us_equity"},
    ]
