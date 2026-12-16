"""Longbridge connector period map must preserve the requested bar duration."""

from __future__ import annotations

from src.trading.connectors.longbridge import sdk as lb


def test_period_map_accepts_project_hour_tokens() -> None:
    assert lb._PERIOD_MAP["1H"] == "Min_60"
    assert lb._PERIOD_MAP["4H"] == "Min_240"
    assert lb._PERIOD_MAP["1h"] == "Min_60"
    assert lb._PERIOD_MAP["4h"] == "Min_240"
    assert lb._PERIOD_MAP["1m"] == "Min_1"
    assert lb._PERIOD_MAP["1M"] == "Month"


def test_candlestick_enums_1H_not_day(monkeypatch) -> None:
    class _Period:
        Min_60 = "Min_60"
        Day = "Day"

    class _Adjust:
        NoAdjust = "NoAdjust"

    class _OpenApi:
        Period = _Period
        AdjustType = _Adjust

    monkeypatch.setattr(lb, "_require_openapi", lambda: _OpenApi)
    period_enum, _ = lb._candlestick_enums("1H")
    assert period_enum == "Min_60"


def test_exact_interval_at_sdk_boundary(monkeypatch):
    from types import SimpleNamespace

    import pytest

    periods = SimpleNamespace(Min_240=240, Min_60=60, Day=1440, Min_1=1, Month="month")
    api = SimpleNamespace(Period=periods, AdjustType=SimpleNamespace(NoAdjust="raw"))
    monkeypatch.setattr(lb, "_require_openapi", lambda: api)
    calls = []
    ctx = SimpleNamespace(candlesticks=lambda *args: calls.append(args) or [])
    monkeypatch.setattr(lb, "_quote_context", lambda cfg: ctx)
    for token, expected in (("4H", 240), ("4h", 240), ("1h", 60), ("1M", "month"), ("1m", 1)):
        lb.get_historical_bars("700.HK", config=object(), period=token)
        assert calls[-1] == ("700.HK", expected, 90, "raw")
    monkeypatch.setattr(lb, "_quote_context", lambda cfg: pytest.fail("unexpected connection"))
    del periods.Min_240
    for token in ("4h", "bad", "5M", ""):
        with pytest.raises(lb.LongbridgeConfigError, match="period|Period"):
            lb.get_historical_bars("700.HK", config=object(), period=token)
    del api.AdjustType.NoAdjust
    with pytest.raises(lb.LongbridgeConfigError, match="NoAdjust"):
        lb.get_historical_bars("700.HK", config=object(), period="1d")
