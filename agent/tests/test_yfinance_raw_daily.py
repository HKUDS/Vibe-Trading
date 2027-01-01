"""Explicit raw daily prices restore traded units without changing the default."""

import pandas as pd
import pytest

from backtest.loaders import yfinance_loader as loader


def bars():
    return pd.DataFrame(dict(Open=[126.0125, 127.58], High=[126.4425, 131.0], Low=[124.5775, 126.0],
        Close=[124.8075, 129.04], Volume=[187630000., 225702700.], **{"Stock Splits": [0., 4.]}),
        index=pd.to_datetime(["2020-08-28", "2020-08-31"]))


def cache_off(monkeypatch):
    monkeypatch.setattr(loader, "loader_cache_get", lambda **kw: None)
    monkeypatch.setattr(loader, "loader_cache_put", lambda **kw: None)


def test_raw_restores_a_split_after_the_requested_window_and_volume(monkeypatch):
    cache_off(monkeypatch)
    calls = []
    def download(*args, **kw):
        calls.append((args, kw))
        return bars()
    monkeypatch.setattr(loader, "_download_history", download)
    result = loader.DataLoader().fetch(["AAPL.US"], "2020-08-28", "2020-08-28", adjustment="raw")
    frame = result["AAPL.US"]
    assert len(frame) == 1 and frame.iloc[0]["close"] == pytest.approx(499.23)
    assert frame.iloc[0]["volume"] == pytest.approx(46907500)
    assert frame.attrs["adjustment"] == "raw"
    args, kw = calls[0]
    assert args[2] > "2020-08-31" and kw == dict(auto_adjust=False, actions=True)


def test_split_date_uses_new_units_and_cash_dividends_do_not_adjust_ohlc():
    frame = bars()
    frame["Dividends"] = [.2, 0]
    raw = loader._restore_traded_units(frame)
    assert raw.iloc[0]["Close"] == pytest.approx(499.23)
    assert raw.iloc[1]["Close"] == 129.04 and raw.iloc[1]["Volume"] == 225702700


def test_raw_cache_is_separate_and_a_cached_adjusted_frame_never_passes(monkeypatch):
    saved, calls = {}, []
    def get(**kw):
        key = tuple(kw["fields"] or [])
        return saved.get(key)
    def put(**kw):
        saved[tuple(kw["fields"] or [])] = kw["frame"].copy()
    def download(*args, **kw):
        calls.append(kw)
        return bars()
    monkeypatch.setattr(loader, "loader_cache_get", get)
    monkeypatch.setattr(loader, "loader_cache_put", put)
    monkeypatch.setattr(loader, "_download_history", download)
    obj = loader.DataLoader()
    default = obj.fetch(["AAPL.US"], "2020-08-28", "2020-08-28")["AAPL.US"]
    raw = obj.fetch(["AAPL.US"], "2020-08-28", "2020-08-28", adjustment="raw")["AAPL.US"]
    again = obj.fetch(["AAPL.US"], "2020-08-28", "2020-08-28", adjustment="raw")["AAPL.US"]
    assert default.iloc[0]["close"] == 124.8075
    assert raw.iloc[0]["close"] == again.iloc[0]["close"] == pytest.approx(499.23)
    assert calls == [{}, dict(auto_adjust=False, actions=True)]
    assert None not in saved and () in saved and ("raw_us_daily_traded_units_v1",) in saved


@pytest.mark.parametrize("change", ["missing", "unknown", "negative"])
def test_missing_or_invalid_split_history_is_rejected_not_stamped_raw(monkeypatch, change):
    cache_off(monkeypatch)
    frame = bars()
    if change == "missing":
        frame = frame.drop(columns=["Stock Splits"])
    else:
        frame.loc[frame.index[1], "Stock Splits"] = float("nan") if change == "unknown" else -1
    monkeypatch.setattr(loader, "_download_history", lambda *a, **kw: frame)
    obj = loader.DataLoader()
    assert obj.fetch(["AAPL.US"], "2020-08-28", "2020-08-28", adjustment="raw") == {}
    assert obj.fetch_errors["AAPL.US"] == "fetch_failed"


def test_non_daily_and_unqualified_raw_reads_do_not_fetch(monkeypatch):
    cache_off(monkeypatch)
    monkeypatch.setattr(loader, "_download_history", lambda *a, **kw: pytest.fail("unsupported raw read"))
    obj = loader.DataLoader()
    assert obj.fetch(["AAPL.US"], "2026-12-24", "2026-12-24", interval="5m", adjustment="raw") == {}
    assert obj.fetch(["00700.HK", "AAPL"], "2026-12-24", "2026-12-24", adjustment="raw") == {}


def test_one_unverified_symbol_does_not_discard_a_verified_raw_symbol(monkeypatch):
    cache_off(monkeypatch)
    data = pd.concat({"FAIL": bars().drop(columns=["Stock Splits"]), "AAPL": bars()}, axis=1)
    monkeypatch.setattr(loader, "_download_history", lambda *a, **kw: data)
    obj = loader.DataLoader()
    result = obj.fetch(["FAIL.US", "AAPL.US"], "2020-08-28", "2020-08-28", adjustment="raw")
    assert set(result) == {"AAPL.US"} and obj.fetch_errors == {"FAIL.US": "fetch_failed"}
    assert result["AAPL.US"].iloc[0]["close"] == pytest.approx(499.23)


def test_action_only_row_is_rejected_instead_of_discarded():
    frame = bars()
    frame.loc[frame.index[1], "Close"] = float("nan")
    with pytest.raises(ValueError, match="split action without"):
        loader._restore_traded_units(frame)


@pytest.mark.parametrize("split", [0., float("nan")])
def test_unpriced_no_action_bulk_padding_is_allowed(split):
    padding = pd.DataFrame({c: [float("nan")] for c in bars().columns}, index=pd.to_datetime(["2020-08-27"]))
    padding["Stock Splits"] = split
    restored = loader._restore_traded_units(pd.concat([padding, bars()]))
    assert len(restored) == 2 and restored.iloc[0]["Close"] == pytest.approx(499.23)


def test_unordered_or_duplicate_action_dates_never_multiply_a_split_twice():
    for frame in (bars().iloc[::-1], pd.concat([bars(), bars().iloc[[1]]])):
        with pytest.raises(ValueError, match="ordered unique session dates"):
            loader._restore_traded_units(frame)
