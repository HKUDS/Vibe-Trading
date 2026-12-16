"""India broker data-bridge loader: envelope adaptation + availability gating.

The loader adapts Shoonya/Dhan ``get_historical_bars`` into the OHLCV frame.
Tests inject a fake broker SDK via ``_resolve_broker`` so no real SDK/creds are
needed; the loader stays unavailable (and inert) when no broker is configured.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

from backtest.loaders import india_broker_loader as mod
from tests.loader_contract import assert_loader_contract
from backtest.loaders.india_broker_loader import DataLoader, _base_symbol, _exchange_for


def _epoch(date_str: str) -> int:
    d = pd.Timestamp(date_str).date()
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())


class _FakeSDK:
    """Minimal stand-in exposing ``get_historical_bars`` like the real connectors."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def resolve_equities(self, venue, tickers):
        return {"RELIANCE": {"native_symbol": "RELIANCE-EQ", "instrument_token": "2885"}}

    def get_historical_bars(self, symbol, *, exchange="NSE", period="1d", limit=90,
                            start_date=None, end_date=None):
        self.calls.append({"symbol": symbol, "exchange": exchange, "period": period})
        return {
            "status": "ok",
            "symbol": symbol,
            "bars": [
                {"time": _epoch("2024-04-01"), "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 1000},
                {"time": _epoch("2024-04-02"), "open": 100.5, "high": 102, "low": 100, "close": 101.5, "volume": 1200},
                {"time": _epoch("2024-05-10"), "open": 110, "high": 112, "low": 109, "close": 111, "volume": 1500},
            ],
        }


def test_symbol_and_exchange_mapping() -> None:
    assert _base_symbol("RELIANCE.NS") == "RELIANCE"
    assert _base_symbol("500325.BO") == "500325"
    assert _exchange_for("RELIANCE.NS") == "NSE"
    assert _exchange_for("500325.BO") == "BSE"


def test_unavailable_when_no_broker(monkeypatch) -> None:
    monkeypatch.setattr(mod, "_resolve_broker", lambda: (None, None))
    loader = DataLoader()
    assert loader.is_available() is False
    assert loader.fetch(["RELIANCE.NS"], "2024-04-01", "2024-04-30") == {}


def test_fetch_parses_and_clips_window(monkeypatch) -> None:
    fake = _FakeSDK()
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("shoonya", fake))
    loader = DataLoader()
    assert loader.is_available() is True

    out = loader.fetch(["RELIANCE.NS"], "2024-04-01", "2024-04-30")
    assert "RELIANCE.NS" in out
    df = out["RELIANCE.NS"]
    # The 2024-05-10 bar is outside the window and must be clipped away.
    assert len(df) == 2
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df.index.name == "trade_date"
    assert_loader_contract(df, context="india broker daily")
    # Broker received the trading symbol on the right exchange.
    assert fake.calls[0]["symbol"] == "RELIANCE-EQ"
    assert fake.calls[0]["exchange"] == "NSE"


def test_error_envelope_yields_no_data(monkeypatch) -> None:
    class _ErrSDK:
        def resolve_equity_ids(self, listings):
            return {("NSE", "TCS"): "11536"}

        def get_historical_bars(self, symbol, **kw):
            return {"status": "error", "error": "no session"}

    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("dhan", _ErrSDK()))
    loader = DataLoader()
    assert loader.fetch(["TCS.NS"], "2024-04-01", "2024-04-30") == {}


def test_unsupported_interval_does_not_silently_fetch_daily(monkeypatch) -> None:
    """Runner ``4H`` must not fall through to broker period ``1d``."""
    fake = _FakeSDK()
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("shoonya", fake))
    loader = DataLoader()
    assert loader.fetch(["RELIANCE.NS"], "2024-04-01", "2024-04-30", interval="4H") == {}
    assert fake.calls == []


def test_supported_1h_still_maps(monkeypatch) -> None:
    fake = _FakeSDK()
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("shoonya", fake))
    loader = DataLoader()
    out = loader.fetch(["RELIANCE.NS"], "2024-04-01", "2024-04-30", interval="1H")
    assert "RELIANCE.NS" in out
    assert fake.calls[0]["period"] == "1h"


def test_lowercase_1h_maps_like_project_token(monkeypatch) -> None:
    """Connector-style ``1h`` must map the same as project ``1H``."""
    fake = _FakeSDK()
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("shoonya", fake))
    loader = DataLoader()
    out = loader.fetch(["RELIANCE.NS"], "2024-04-01", "2024-04-30", interval="1h")
    assert "RELIANCE.NS" in out
    assert fake.calls[0]["period"] == "1h"


def test_lowercase_1d_maps_to_daily(monkeypatch) -> None:
    fake = _FakeSDK()
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("shoonya", fake))
    loader = DataLoader()
    out = loader.fetch(["RELIANCE.NS"], "2024-04-01", "2024-04-30", interval="1d")
    assert "RELIANCE.NS" in out
    assert fake.calls[0]["period"] == "1d"


class _SessionSdk:
    """Returns the newest ``limit`` NSE bars of March 2026, like Zerodha."""

    seen: tuple | None = None

    def get_historical_bars(self, symbol, *, exchange="NSE", period="1d", limit=90):
        _SessionSdk.seen = (period, limit)
        freq = "1min" if period == "1m" else "5min"
        idx = pd.date_range("2026-03-02 09:15", "2026-03-31 15:25", freq=freq)
        idx = idx[(idx.dayofweek < 5) & (idx.time >= dt.time(9, 15)) & (idx.time <= dt.time(15, 25))]
        bars = [
            # Kite epochs are instants of IST wall times (zerodha/sdk.py).
            {"time": int(t.tz_localize("Asia/Kolkata").timestamp()), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}
            for t in idx
        ]
        return {"status": "ok", "bars": bars[-limit:]}


def test_intraday_limit_is_sized_in_bars_not_calendar_days(monkeypatch) -> None:
    """A month of 5-minute bars is ~1,600 bars, not 30 (#2504)."""
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("zerodha", _SessionSdk()))
    monkeypatch.setattr(mod.pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2026-03-31 16:00")))
    frame = DataLoader().fetch(["RELIANCE.NS"], "2026-03-02", "2026-03-31", interval="5m")["RELIANCE.NS"]
    period, limit = _SessionSdk.seen
    assert period == "5m"
    assert limit == 22 * 75
    assert frame.index[0] == pd.Timestamp("2026-03-02 09:15", tz="Asia/Kolkata")
    assert frame.index.normalize().nunique() == 22


def test_daily_limit_counts_weekdays(monkeypatch) -> None:
    monkeypatch.setattr(mod.pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2026-06-30")))
    assert mod._bar_limit("1d", "2026-01-01", "2026-06-30") == len(pd.bdate_range("2026-01-01", "2026-06-30"))
    assert mod._bar_limit("1d", "2026-06-29", "2026-06-30") == mod._MIN_BARS
    assert mod._bar_limit("1m", "2025-01-01", "2026-06-30") == mod._MAX_BARS


def test_capped_window_warns_with_the_first_date(monkeypatch, caplog) -> None:
    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("zerodha", _SessionSdk()))
    monkeypatch.setattr(mod.pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2026-03-31 16:00")))
    with caplog.at_level("WARNING"):
        frame = DataLoader().fetch(["RELIANCE.NS"], "2026-03-02", "2026-03-31", interval="1m")
    assert _SessionSdk.seen[1] == mod._MAX_BARS
    first = frame["RELIANCE.NS"].index[0]
    assert first.normalize() > pd.Timestamp("2026-03-02", tz="Asia/Kolkata")
    assert "capped at 2000 bars" in caplog.text
    assert str(first) in caplog.text


def test_dhan_master_resolves_exchange_before_request_and_keeps_ist_date(monkeypatch):
    from types import SimpleNamespace

    import requests
    from src.trading.connectors.dhan import sdk

    master = b"""SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL
NSE,E,1,EQUITY,XYZ
BSE,E,222222,EQUITY,XYZ
NSE,D,2,FUTSTK,XYZ
BSE,E,3,EQUITY,AMBIG
BSE,E,4,EQUITY,AMBIG
"""
    lookups = []
    calls = []

    def download(url, **kwargs):
        lookups.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = master
        response._content_consumed = True
        return response

    def fetch(symbol, *, security_id, exchange_segment, period, limit):
        calls.append((symbol, security_id, exchange_segment))
        epoch = int(pd.Timestamp("2024-04-01", tz="Asia/Kolkata").timestamp())
        return {"status": "ok", "bars": [
            dict(time=epoch, open=2, high=3, low=1, close=2, volume=42)
        ]}

    monkeypatch.setattr(mod, "_resolve_broker", lambda: ("dhan", sdk))
    monkeypatch.setattr(sdk, "_require_dhan", lambda: SimpleNamespace(
        Security=SimpleNamespace(COMPACT_CSV_URL="https://example.invalid/master.csv")))
    monkeypatch.setattr(requests, "get", download)
    monkeypatch.setattr(sdk, "get_historical_bars", fetch)
    result = DataLoader().fetch(["XYZ.NS", "222222.BO", "AMBIG.BO", "MISSING.NS"], "2024-04-01", "2024-04-02")
    assert list(result) == ["XYZ.NS", "222222.BO"]
    assert len(lookups) == 1
    assert calls == [("XYZ", "1", "NSE_EQ"), ("222222", "222222", "BSE_EQ")]
    for frame in result.values():
        assert list(frame.index) == [pd.Timestamp("2024-04-01")]


def test_loader_skips_unconfigured_sdks(monkeypatch, tmp_path):
    from src.trading.connectors.dhan import sdk as dhan
    from src.trading.connectors.shoonya import sdk as shoonya
    from src.trading.connectors.zerodha import sdk as zerodha

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(zerodha, "zerodha_available", lambda: False)
    monkeypatch.setattr(shoonya, "_installed", lambda: True)
    monkeypatch.setattr(dhan, "_installed", lambda: True)
    assert not DataLoader().is_available()
    monkeypatch.setattr(dhan, "load_config", lambda: dhan.DhanConfig(client_id="demo", access_token="fixture"))
    assert mod._resolve_broker() == ("dhan", dhan)


def test_dhan_directory_discovery_stays_public_and_exchange_scoped(tmp_path, monkeypatch):
    import json
    import pytest
    import requests
    from src.trading import profiles, service
    from src.trading.connectors.dhan import sdk
    from src.tools.symbol_search_tool import SymbolSearchTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(sdk, "load_config", lambda: pytest.fail("unexpected private configuration"))
    monkeypatch.setattr(sdk, "_dhan_client", lambda *_: pytest.fail("unexpected broker session"))
    seen = []

    def directory(client, url, **kwargs):
        seen.append(url)
        assert not client.trust_env and kwargs.pop("allow_redirects") is False
        assert set(kwargs) == {"timeout"}
        response = requests.Response()
        response.status_code = 200
        response._content_consumed = True
        response._content = b"""EXCH_ID,SEGMENT,SECURITY_ID,INSTRUMENT,UNDERLYING_SYMBOL
NSE,E,101,EQUITY,XYZ
BSE,E,102,EQUITY,XYZ
NSE,D,103,FUTSTK,XYZ
NSE,E,104,EQUITY,AMB
NSE,E,105,EQUITY,AMB
"""
        return response

    monkeypatch.setattr(requests.Session, "get", directory)
    for profile in ("dhan-live-sdk-readonly", "dhan-paper-sdk", "dhan-paper-trade"):
        profiles.save_selected_profile_id(profile)
        for query, venue, number in (("xyz.ns", "NSE", "101"), ("XYZ.BO", "BSE", "102"), ("102.BO", "BSE", "102")):
            result = json.loads(SymbolSearchTool().execute(query=query))
            [row] = result["data"]["candidates"]
            assert row["source"] == "dhan" and row["profile_id"] == profile
            assert row["security_id"] == number and row["symbol"] == query.upper()
            assert row["exchange_segment"] == venue + "_EQ"
            assert seen[-1] == f"https://api.dhan.co/v2/instrument/{venue}_EQ"
        assert service.search_instruments("AMB.NS", profile)["instruments"] == []
        assert service.search_instruments("XYZ.NS", profile, profile="live")["status"] == "error"
        assert service.search_instruments("XYZ", profile)["instruments"] == []
    assert len(seen) == 12


def test_dhan_equity_directory_follows_only_the_selected_segments_public_file(monkeypatch):
    import pytest
    import requests
    from src.trading.connectors.dhan import sdk

    start = "https://api.dhan.co/v2/instrument/NSE_EQ"
    expected = "https://s3.ap-south-1.amazonaws.com/dhan-prod-images/api-data/scrip-master_NSE_EQ.csv"
    seen = []

    def send(client, request, **kwargs):
        assert not client.trust_env and not kwargs["allow_redirects"]
        assert "Cookie" not in request.headers and "Authorization" not in request.headers
        seen.append(request.url)
        response = requests.Response()
        response._content_consumed = True
        response._content = b"EXCH_ID,SEGMENT,SECURITY_ID,INSTRUMENT,UNDERLYING_SYMBOL\nNSE,E,101,EQUITY,XYZ\n"
        if request.url == start or repeat:
            response.status_code = 302
            response.headers["Location"] = destination
            client.cookies.set("session", "fixture")
        else:
            response.status_code = 200
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    destination, repeat = expected, False
    assert sdk.search_instruments("XYZ.NS")["instruments"][0]["security_id"] == "101"
    assert seen == [start, expected]
    signed = expected + "?" + "&".join("X-Amz-" + key + "=fixture" for key in (
        "Algorithm", "Credential", "Date", "Expires", "Security-Token", "Signature", "SignedHeaders",
    ))
    seen.clear()
    destination = signed
    assert sdk.search_instruments("XYZ.NS")["instruments"][0]["security_id"] == "101"
    assert seen == [start, signed]
    for destination in (expected.replace("NSE", "BSE"), expected + "?x=1", signed + "&x=1", "https://example.org/file"):
        seen.clear()
        with pytest.raises(ValueError, match="Unexpected Dhan"):
            sdk.search_instruments("XYZ.NS")
        assert seen == [start]
    destination, repeat = expected, True
    seen.clear()
    with pytest.raises(ValueError, match="Unexpected Dhan"):
        sdk.search_instruments("XYZ.NS")
    assert seen == [start, expected]


    def timeout(client, request, **kwargs):
        if request.url == start:
            return send(client, request, **kwargs)
        raise requests.Timeout(request.url)

    destination, repeat = signed, False
    monkeypatch.setattr(requests.Session, "send", timeout)
    with pytest.raises(ValueError, match="Check connectivity") as error:
        sdk.search_instruments("XYZ.NS")
    assert "fixture" not in str(error.value)
