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

    def get_historical_bars(self, symbol, *, exchange="NSE", period="1d", limit=90):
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
    # Broker received the bare symbol on the right exchange.
    assert fake.calls[0]["symbol"] == "RELIANCE"
    assert fake.calls[0]["exchange"] == "NSE"


def test_error_envelope_yields_no_data(monkeypatch) -> None:
    class _ErrSDK:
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
