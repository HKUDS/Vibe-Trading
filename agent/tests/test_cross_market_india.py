"""Offline contract checks for India's B3 inputs."""

from datetime import date, time
from unittest.mock import Mock

import pandas as pd
import pytest

from backtest.cross_market_india import (
    NSECalendar,
    align_inr_fx,
    inr_equity_to_usd,
    inr_returns_to_usd,
    load_inr_fx,
    make_india_sleeve,
)
from backtest.engines.india_equity import IndiaEquityEngine


def test_nse_closed_holidays_and_regular_session() -> None:
    calendar = NSECalendar("2026-11-23", "2026-12-27")
    assert not calendar.is_trading_day("2026-11-24")
    assert not calendar.is_trading_day("2026-12-25")
    assert not calendar.is_trading_day("2026-11-28")  # Mock trading only.
    (session,) = calendar.sessions[date(2026, 11, 30)]
    assert session.opens_at.isoformat() == "2026-11-30T09:15:00+05:30"
    assert session.closes_at.isoformat() == "2026-11-30T15:30:00+05:30"
    assert not session.special
    assert calendar.can_trade(pd.Timestamp("2026-11-30T03:45:00Z"))
    assert not calendar.can_trade(pd.Timestamp("2026-11-30T10:00:00Z"))


def test_xbom_historical_holidays_are_used() -> None:
    calendar = NSECalendar("2024-10-02", "2024-10-02")
    assert not calendar.is_trading_day("2024-10-02")


def test_muhurat_and_dated_saturday_openings() -> None:
    calendar = NSECalendar(
        "2026-11-07",
        "2026-11-09",
        overrides={date(2026, 11, 7): ((time(9, 15), time(10)),)},
    )
    (session,) = calendar.sessions[date(2026, 11, 8)]
    assert session.special
    assert session.opens_at.isoformat() == "2026-11-08T14:20:00+05:30"
    assert session.closes_at.isoformat() == "2026-11-08T15:30:00+05:30"
    assert calendar.can_trade(session.opens_at)
    assert not calendar.can_trade(session.closes_at)
    (saturday,) = calendar.sessions[date(2026, 11, 7)]
    assert saturday.special and calendar.can_trade(saturday.opens_at)


def test_fx_leaves_leading_gaps_and_carries_last_available_rate() -> None:
    dates = pd.to_datetime(
        [
            "2025-01-02T10:00Z",
            "2025-01-03T10:00Z",
            "2025-01-06T10:00Z",
            "2025-01-07T10:00Z",
        ],
        utc=True,
    )
    rates = pd.Series(
        [80.0, 100.0],
        index=pd.to_datetime(["2025-01-02T17:00Z", "2025-01-06T17:00Z"], utc=True),
    )
    aligned = align_inr_fx(dates, rates)
    pd.testing.assert_series_equal(
        aligned, pd.Series([float("nan"), 80, 80, 100], index=dates)
    )
    equity = inr_equity_to_usd(pd.Series(800.0, index=dates), rates)
    assert equity.iloc[1:].tolist() == [10.0, 10.0, 8.0]
    returns = inr_returns_to_usd(pd.Series(0.0, index=dates), rates)
    assert returns.iloc[:2].isna().all()
    assert returns.iloc[2:].tolist() == pytest.approx([0.0, -0.2])


def test_vibe_loader_uses_inr_per_usd_without_same_day_lookahead() -> None:
    opened = pd.Timestamp("2025-01-03T00:00:00Z")
    chart = Mock(
        return_value=([{"trade_date": int(opened.timestamp()), "close": 85.0}], "INR")
    )
    rates = load_inr_fx("2025-01-03", "2025-01-06", chart=chart)
    (symbol,) = chart.call_args.args
    assert symbol == "INR=X"
    assert chart.call_args.kwargs["interval"] == "1d"
    assert chart.call_args.kwargs["period1"] < int(opened.timestamp())
    assert rates.index[0] == pd.Timestamp("2025-01-05T00:00:00Z")
    assert rates.iloc[0] == 85.0


def test_sleeve_uses_native_engine_costs_and_session_hook() -> None:
    config = {"initial_cash": 0, "in_brokerage": 0.001, "in_dp_charge": 12.0}
    native = IndiaEquityEngine(config)
    calendar = NSECalendar("2026-11-24", "2026-11-25")
    frames, targets = {}, pd.DataFrame()
    factory = Mock()
    result = make_india_sleeve(
        config, frames, targets, calendar, sleeve_factory=factory
    )
    assert result is factory.return_value
    engine, currency, bars, decisions, can_trade = factory.call_args.args
    assert type(engine) is IndiaEquityEngine
    assert (currency, bars) == ("INR", frames)
    assert decisions is targets
    assert not can_trade(pd.Timestamp("2026-11-24T04:00Z"))
    assert can_trade(pd.Timestamp("2026-11-25T04:00Z"))
    for is_open in (True, False):
        assert engine.calc_commission(100, 500, 1, is_open) == native.calc_commission(
            100, 500, 1, is_open
        )
