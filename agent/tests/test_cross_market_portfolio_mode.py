"""Hand-accounted fixtures for cash conservation, calendars and causal FX."""

from __future__ import annotations

from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from backtest.cross_market import (
    FXBook,
    run_portfolio,
    run_single_market,
    validate_config,
)
from backtest.cross_market_hk import DatedHKEngine
from backtest.cross_market_native import NativeSleeve
from backtest.engines.global_equity import GlobalEquityEngine
from backtest.engines.india_equity import IndiaEquityEngine


def config(markets):
    return {
        "markets": {m: {"weight": w} for m, w in markets.items()},
        "rebalance": "weekly",
        "base_currency": "USD",
    }


def sleeve(
    market,
    prices=(100, 110),
    days=("2024-01-02", "2024-01-03"),
    calendar=lambda _: True,
):
    code, currency, hour = {
        "us": ("AAPL", "USD", 14),
        "hk": ("0700.HK", "HKD", 1),
        "in": ("INFY.NS", "INR", 4),
    }[market]
    index = pd.to_datetime([d + f"T{hour:02d}:30:00Z" for d in days])
    frame = pd.DataFrame(
        {
            "open": 100.0,
            "close": list(prices),
            "volume": 10000.0,
            "close_at": index + pd.Timedelta(hours=6),
        },
        index=index,
    )
    cfg = {
        "initial_cash": 0,
        "position_adjustment": "rebalance",
        "slippage_us": 0.0,
        "slippage_hk": 0.0,
        "hk_lot_sizes": {code: 1},
        "slippage": 0.0,
    }
    engine = (
        IndiaEquityEngine(cfg)
        if market == "in"
        else (DatedHKEngine(cfg) if market == "hk" else GlobalEquityEngine(cfg))
    )
    targets = pd.DataFrame(
        {code: [0.5]}, index=pd.to_datetime(["2024-01-01T23:00:00Z"])
    )
    return NativeSleeve(engine, currency, {code: frame}, targets, calendar)


def run(sleeves, rates=None):
    weights = {m: 1 / len(sleeves) for m in sleeves}
    quotes = rates or {
        "HKD": pd.Series([7.8], index=pd.to_datetime(["2024-01-01T00:00:00Z"])),
        "INR": pd.Series([83.0], index=pd.to_datetime(["2024-01-01T00:00:00Z"])),
    }
    return run_portfolio(
        config(weights),
        sleeves,
        FXBook(quotes),
        100000,
        "2024-01-02T00:00:00Z",
        "2024-01-03T23:59:59.999999Z",
    )


def test_hand_computed_us_value_and_no_daily_retrade():
    native = sleeve("us")
    result = run({"us": native})
    assert result.equity.equity_usd.tolist() == pytest.approx([100000, 105000])
    assert native.trade_count == 1
    assert result.metrics["return"] == pytest.approx(0.05)
    assert result.metrics["contribution_to_return"]["us"] == pytest.approx(0.05)


def test_three_market_book_reconciles_and_india_costs_remain_native():
    natives = {m: sleeve(m) for m in ("us", "in", "hk")}
    result = run(natives)
    last = result.equity.iloc[-1]
    assert last.equity_usd == pytest.approx(
        last.reserve_usd + last.us_usd + last.in_usd + last.hk_usd
    )
    assert sum(result.metrics["contribution_to_return"].values()) == pytest.approx(
        result.metrics["return"]
    )
    assert len(natives["in"].engine.fill_records) == 1
    assert natives["in"].cash < 100000 / 3 * 83 / 2


def test_hk_holiday_does_not_fill_but_us_opens():
    hk = sleeve("hk", calendar=lambda ts: ts.date().isoformat() != "2024-01-02")
    us = sleeve("us")
    run({"us": us, "hk": hk})
    assert us.engine.fill_records[0].timestamp.date().isoformat() == "2024-01-02"
    assert all(
        f.timestamp.date().isoformat() != "2024-01-02" for f in hk.engine.fill_records
    )


def test_constant_one_fx_is_identical_to_usd_numeraire():
    a, b = sleeve("us"), sleeve("us")
    b.currency = "HKD"
    quotes = {"HKD": pd.Series([1.0], index=pd.to_datetime(["2024-01-01T00:00:00Z"]))}
    pd.testing.assert_frame_equal(run({"us": a}).equity, run({"us": b}, quotes).equity)


def test_fx_never_backfills_and_future_quote_cannot_change_earlier_rate():
    series = pd.Series(
        [7.8, 7.9], index=pd.to_datetime(["2024-01-02T00:00Z", "2024-01-03T00:00Z"])
    )
    book = FXBook({"HKD": series})
    with pytest.raises(ValueError, match="prior FX"):
        book.rate("HKD", "2024-01-01T23:59Z")
    assert book.rate("HKD", "2024-01-02T12:00Z") == 7.8
    with pytest.raises(ValueError, match="stale"):
        book.rate("HKD", "2024-02-01T12:00Z")


@pytest.mark.parametrize(
    "weights",
    [
        {"us": 0.4, "hk": 0.3},
        {"us": 1.1, "hk": -0.1},
        {"us": float("nan")},
        {"us": True},
    ],
)
def test_invalid_weights_rejected(weights):
    with pytest.raises(ValueError):
        validate_config(config(weights))


def test_naive_fx_and_duplicate_observations_rejected():
    with pytest.raises(ValueError, match="timezone"):
        FXBook({"HKD": pd.Series([7.8], index=pd.to_datetime(["2024-01-01"]))})
    with pytest.raises(ValueError, match="unique"):
        FXBook(
            {
                "HKD": pd.Series(
                    [7.8, 7.9],
                    index=pd.to_datetime(["2024-01-01Z".replace("Z", "T00:00Z")] * 2),
                )
            }
        )


def test_dated_hk_duty_and_board_lots():
    engine = DatedHKEngine(
        {
            "hk_lot_sizes": {"0700.HK": 100},
            "hk_commission": 0,
            "hk_levy": 0,
            "hk_settlement": 0,
        }
    )
    engine._active_symbol = "0700.HK"
    assert engine.round_size(250, 100) == 200
    for day, duty in (("2022-01-05", 130), ("2024-01-05", 100)):
        engine._bar_ts = pd.Timestamp(day)
        assert engine.calc_commission(1000, 100, 1, True) == pytest.approx(duty)
        assert engine.calc_commission(1000, 100, 1, False) == pytest.approx(duty)


def test_single_market_dispatch_preserves_pipeline_result_and_arguments():
    engine = Mock()
    result = {"sharpe": 1.234, "return": -0.12}
    engine.run_backtest.return_value = result
    params = {"initial_cash": 1000}
    assert run_single_market(engine, params, bars_per_year=252) is result
    engine.run_backtest.assert_called_once_with(params, bars_per_year=252)


def test_unknown_future_target_not_used_and_borrowing_rejected():
    native = sleeve("us")
    native.targets.index = pd.to_datetime(["2024-01-03T15:00Z"])
    result = run({"us": native})
    assert not native.engine.fill_records
    assert np.allclose(result.equity.equity_usd, 100000)
    with pytest.raises(ValueError, match="available"):
        native.transfer(-200000)


def test_weekly_budget_does_not_trim_midweek_profits_or_transfer_daily():
    native = sleeve(
        "us", prices=(100, 110, 121), days=("2024-01-02", "2024-01-03", "2024-01-04")
    )
    frame = native.frames["AAPL"]
    frame.iloc[2, frame.columns.get_loc("open")] = 110
    result = run_portfolio(
        config({"us": 1}),
        {"us": native},
        FXBook({}),
        100000,
        "2024-01-02T00:00Z",
        "2024-01-04T23:59:59.999999Z",
    )
    assert len(result.transfers) == 1
    assert len(native.engine.fill_records) == 1
    assert result.equity.equity_usd.iloc[-1] == pytest.approx(110500)


def test_flat_local_book_follows_inverse_fx_path_without_future_fill():
    native = sleeve("us", prices=(100, 100))
    native.currency = "HKD"
    rates = {
        "HKD": pd.Series(
            [7.8, 7.9], index=pd.to_datetime(["2024-01-01T00:00Z", "2024-01-03T00:00Z"])
        )
    }
    result = run({"us": native}, rates)
    assert result.equity.equity_usd.tolist() == pytest.approx(
        [100000, 100000 * 7.8 / 7.9]
    )
