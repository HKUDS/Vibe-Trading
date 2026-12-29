"""HSI roster, provider coverage and cache identity regressions."""

from dataclasses import replace

import pandas as pd
import pytest

from src import market_data
from src.factors.universes import hsi
from src.factors.universes.registry import BENCH_UNIVERSES
from src.tools import alpha_bench_tool

START = "2026-12-07"
END = "2026-12-17"


def test_dated_official_roster_and_partial_prices(monkeypatch):
    requests = []

    def read_prices(**kwargs):
        requests.append(kwargs)
        requested = kwargs["codes"]
        frame = pd.DataFrame(
            {"open": [4.0, 8.0], "high": [6.0, 9.0], "low": [3.0, 7.0],
             "close": [5.0, 8.0], "volume": [120.0, 200.0]},
            index=pd.to_datetime([START, "2026-12-18"]),
        )
        return {
            code: frame for code in requested if code in {"0005.HK", "0700.HK"}
        } | {"_provenance": {"0005.HK": {"source": "tencent", "adjustment_basis": "raw"}}}

    monkeypatch.setattr(market_data, "fetch_market_data", read_prices)
    result = hsi.load_panel(START, END)
    symbols = [code for request in requests for code in request["codes"]]
    assert len(symbols) == len(set(symbols)) == 95
    assert "0881.HK" not in symbols
    assert "3750.HK" in symbols
    assert all(len(item["codes"]) <= hsi.PRICE_BATCH_SIZE for item in requests)
    assert all(item["as_frames"] and item["include_provenance"] for item in requests)
    assert list(result["close"].index) == [pd.Timestamp(START)]
    assert result["volume"].iloc[0]["0700.HK"] == 120
    assert result["vwap"].iloc[0]["0700.HK"] == 4.5
    assert result["sector"].iloc[0]["0700.HK"] == "Information Technology"
    assert result["_meta"]["fetched_instruments"] == 2
    assert len(result["_meta"]["missing_instruments"]) == 93
    assert result["_meta"]["constituent_effective_date"] == "2026-12-07"
    assert result["_meta"]["point_in_time_membership"] is False
    assert result["_meta"]["degraded"] is True


def test_provider_cannot_replace_a_requested_constituent(monkeypatch):
    def wrong_set(**kwargs):
        return {code: pd.DataFrame() for code in ["0881.HK", *kwargs["codes"][1:]]}

    monkeypatch.setattr(market_data, "fetch_market_data", wrong_set)
    with pytest.raises(RuntimeError, match="outside the HSI request"):
        hsi.load_panel(START, END)


def test_hsi_cache_is_isolated_between_roster_versions(monkeypatch, tmp_path):
    loaded = []
    monkeypatch.setattr(alpha_bench_tool, "get_runtime_root", lambda: tmp_path)

    def load(start, end):
        loaded.append((start, end))
        return {"close": pd.DataFrame({"0005.HK": [1]})}

    current = replace(hsi.UNIVERSE, load=load)
    monkeypatch.setitem(BENCH_UNIVERSES, "hsi", current)
    period = f"{START}/{END}"
    alpha_bench_tool._load_universe_panel("hsi", period)
    alpha_bench_tool._load_universe_panel("hsi", period)
    assert loaded == [(START, END)]

    monkeypatch.setitem(BENCH_UNIVERSES, "hsi", replace(current, cache_version="2027-03-01"))
    alpha_bench_tool._load_universe_panel("hsi", period)
    assert loaded == [(START, END), (START, END)]
