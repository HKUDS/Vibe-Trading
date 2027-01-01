"""Focused accounting and metric regressions for the options engine."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from backtest.engines.options_portfolio import _calc_options_metrics


def test_empty_equity_returns_json_safe_undefined_metrics() -> None:
    metrics = _calc_options_metrics(pd.Series(dtype=float), 100.0, [])

    assert metrics["final_value"] is None
    assert metrics["annual_return"] is None
    assert metrics["warnings"]
    json.dumps(metrics, allow_nan=False)


def test_single_equity_point_reports_observed_final_value() -> None:
    metrics = _calc_options_metrics(pd.Series([99.0]), 100.0, [])

    assert metrics["final_value"] == 99.0
    assert metrics["total_return"] == -0.01
    assert metrics["annual_return"] is None
    json.dumps(metrics, allow_nan=False)


def test_zero_final_equity_has_real_annual_return() -> None:
    metrics = _calc_options_metrics(pd.Series([100.0, 0.0]), 100.0, [])

    assert metrics["final_value"] == 0.0
    assert metrics["total_return"] == -1.0
    assert metrics["annual_return"] == -1.0
    json.dumps(metrics, allow_nan=False)


def test_negative_final_equity_does_not_create_complex_annual_return() -> None:
    metrics = _calc_options_metrics(
        pd.Series([100.0, 100.0, 100.0, 100.0, -10.0]), 100.0, []
    )

    assert metrics["final_value"] == -10.0
    assert metrics["total_return"] == -1.1
    assert metrics["annual_return"] is None
    assert any("negative" in warning for warning in metrics["warnings"])
    json.dumps(metrics, allow_nan=False)


@pytest.mark.parametrize("terminal", [np.nan, np.inf, -np.inf])
def test_non_finite_final_equity_is_json_safe(terminal: float) -> None:
    metrics = _calc_options_metrics(pd.Series([100.0, terminal]), 100.0, [])

    assert metrics["final_value"] is None
    assert metrics["total_return"] is None
    assert metrics["annual_return"] is None
    json.dumps(metrics, allow_nan=False)


def test_annual_return_exponent_uses_elapsed_bars_not_bars_minus_one() -> None:
    """annual_return must annualise over len(equity) elapsed bars, matching
    backtest.metrics.calc_metrics's convention, not len(equity) - 1."""
    equity = pd.Series([100.5, 101.0])
    metrics = _calc_options_metrics(equity, 100.0, [], bars_per_year=252)

    total_ret = equity.iloc[-1] / 100.0 - 1
    expected = (1 + total_ret) ** (252 / len(equity)) - 1

    assert metrics["annual_return"] == pytest.approx(expected)


def test_normal_positive_equity_metrics_remain_finite() -> None:
    metrics = _calc_options_metrics(
        pd.Series([100.0, 110.0, 104.5, 115.0, 103.5, 120.0]),
        100.0,
        [],
    )

    assert metrics["final_value"] == 120.0
    assert metrics["annual_return"] is not None
    assert metrics["sharpe"] is not None
    assert metrics["max_drawdown"] is not None
    assert metrics["calmar"] is not None
    assert metrics["sortino"] is not None
    json.dumps(metrics, allow_nan=False)


def test_non_positive_bars_per_year_keeps_all_metrics_json_safe() -> None:
    metrics = _calc_options_metrics(
        pd.Series([100.0, 110.0, 104.5, 115.0]),
        100.0,
        [],
        bars_per_year=0,
    )

    assert metrics["annual_return"] is None
    assert metrics["sharpe"] is None
    assert metrics["sortino"] is None
    json.dumps(metrics, allow_nan=False)


def test_minute_bar_annualization_does_not_overflow() -> None:
    """1m OKX bars_per_year can OverflowError on modest equity growth."""
    equity = pd.Series(np.linspace(1e5, 1.2e5, 100))
    metrics = _calc_options_metrics(equity, 1e5, [], bars_per_year=525_600)

    assert metrics["final_value"] == 120_000.0
    assert metrics["total_return"] == pytest.approx(0.2)
    assert metrics["annual_return"] is None
    assert any("non-finite" in warning for warning in metrics["warnings"])
    json.dumps(metrics, allow_nan=False)


def test_daily_bar_annualization_still_finite() -> None:
    equity = pd.Series(np.linspace(1e5, 1.2e5, 100))
    metrics = _calc_options_metrics(equity, 1e5, [], bars_per_year=252)

    assert metrics["annual_return"] is not None
    assert np.isfinite(metrics["annual_return"])
    json.dumps(metrics, allow_nan=False)
def test_null_and_non_numeric_trade_pnl_handled_safely() -> None:
    """Trades containing pnl: None or non-numeric strings must not raise TypeError."""
    trades = [
        {"pnl": None},
        {"pnl": "invalid"},
        {"pnl": 100.0},
        {"pnl": -50.0},
    ]
    metrics = _calc_options_metrics(pd.Series([100.0, 150.0]), 100.0, trades)
    assert metrics["trade_count"] == 4
    assert metrics["win_rate"] == 0.5
    assert metrics["profit_loss_ratio"] == 2.0
    ignored_warnings = [w for w in metrics["warnings"] if "Ignored PnL" in w]
    assert ignored_warnings and "2 trade records" in ignored_warnings[0]
    json.dumps(metrics, allow_nan=False)


def test_all_numeric_trade_pnl_emits_no_ignored_warning() -> None:
    """Clean numeric trades must not trigger the ignored-PnL warning."""
    trades = [{"pnl": 100.0}, {"pnl": -50.0}, {"pnl": 0.0}]
    metrics = _calc_options_metrics(pd.Series([100.0, 150.0]), 100.0, trades)
    assert not any("Ignored PnL" in w for w in metrics["warnings"])
    json.dumps(metrics, allow_nan=False)


def test_bars_per_year_none_does_not_crash() -> None:
    # The runner passes bars_per_year=None for cross-market baskets
    # (calendar-day convention). All three guards used to raise
    # TypeError ('<=' / '>' not supported between NoneType and int).
    # Zigzag path provides nonzero volatility and downside deviation.
    equity = pd.Series(
        [100.0, 90.0, 95.0, 85.0, 92.0, 80.0],
        index=pd.date_range("2026-01-01", periods=6, freq="D"),
    )
    metrics = _calc_options_metrics(equity, 100.0, [], bars_per_year=None)

    assert metrics["sharpe"] is not None
    assert metrics["sortino"] is not None
    assert metrics["annual_return"] is not None
    assert not any(
        "positive bars_per_year" in w or "bars_per_year" in w for w in metrics["warnings"]
    )
    json.dumps(metrics, allow_nan=False)


def test_bars_per_year_none_on_degenerate_span_falls_back_to_default() -> None:
    # A one-bar equity curve has no calendar span to derive from; it must
    # fall back to the default factor instead of raising.
    equity = pd.Series(
        [99.0], index=pd.date_range("2026-01-01", periods=1, freq="D")
    )
    metrics = _calc_options_metrics(equity, 100.0, [], bars_per_year=None)
    assert metrics["final_value"] == 99.0
    json.dumps(metrics, allow_nan=False)


def test_profit_loss_ratio_undefined_when_no_closed_trade_lost() -> None:
    """No losing close: the ratio has no denominator, and 0.0 would rank the run last."""
    trades = [{"pnl": 100.0}, {"pnl": 50.0}]
    metrics = _calc_options_metrics(pd.Series([100.0, 250.0]), 100.0, trades)
    assert metrics["win_rate"] == 1.0
    assert metrics["profit_loss_ratio"] is None
    json.dumps(metrics, allow_nan=False)


def test_profit_loss_ratio_zero_without_closed_trades() -> None:
    metrics = _calc_options_metrics(pd.Series([100.0, 100.0]), 100.0, [])
    assert metrics["profit_loss_ratio"] == 0.0


@pytest.mark.parametrize("bars_per_year", [252, 365, None])
@pytest.mark.parametrize(
    "values,mean_return,downside_mean_square",
    [
        ([100.0, 99.0, 98.01, 100.9503], 0.01 / 4, 0.0002 / 4),
        ([100.0, 99.0, 101.97], 0.02 / 3, 0.0001 / 3),
        ([100.0, 99.0, 97.02, 102.8412], 0.03 / 4, 0.0005 / 4),
        ([100.0, 99.0, 98.01], -0.02 / 3, 0.0002 / 3),
        ([100.0, 99.0], -0.01 / 2, 0.0001 / 2),
    ],
    ids=["equal-losses", "single-loss", "unequal-losses", "all-losses", "one-period"],
)
def test_sortino_uses_full_sample_downside_deviation(
    values: list[float],
    mean_return: float,
    downside_mean_square: float,
    bars_per_year: int | None,
) -> None:
    equity = pd.Series(
        values, index=pd.date_range("2026-01-01", periods=len(values), freq="D")
    )
    metrics = _calc_options_metrics(equity, 100.0, [], bars_per_year=bars_per_year)

    # Hand-derived moments use the cash-seeded period returns. equity[0] equals
    # initial_cash in every case here, so the seed contributes one 0.0
    # observation: every legacy denominator grows by one.
    annualization = bars_per_year
    if annualization is None:
        annualization = int(len(values) * 365.25 / (len(values) - 1))
    expected = mean_return / np.sqrt(downside_mean_square) * np.sqrt(annualization)
    assert metrics["sortino"] == pytest.approx(expected, abs=5e-5)
    assert not any("Sortino" in warning for warning in metrics["warnings"])
    json.dumps(metrics, allow_nan=False)


@pytest.mark.parametrize(
    "values,bars_per_year",
    [
        ([], 252),
        ([100.0], 252),
        ([100.0, 101.0, 102.0], 252),
        ([100.0, 100.0, 100.0], 252),
        ([100.0, 100.0 - 1e-11], 252),
        ([100.0, 0.0, 50.0], 252),
        ([100.0, np.nan, 99.0], 252),
        ([100.0, np.inf], 252),
        ([100.0, 99.0, 101.97], 0),
        ([100.0, 99.0, 101.97], -1),
    ],
    ids=[
        "empty",
        "single-point",
        "no-losses",
        "flat",
        "below-threshold",
        "nonfinite-returns",
        "nan-equity",
        "infinite-equity",
        "zero-annualization",
        "negative-annualization",
    ],
)
def test_sortino_undefined_cases_remain_json_safe(
    values: list[float], bars_per_year: int
) -> None:
    metrics = _calc_options_metrics(
        pd.Series(values, dtype=float), 100.0, [], bars_per_year=bars_per_year
    )

    assert metrics["sortino"] is None
    assert any("Sortino" in warning for warning in metrics["warnings"])
    json.dumps(metrics, allow_nan=False)


def test_max_drawdown_counts_the_drop_from_initial_cash() -> None:
    # The first recorded bar already reflects the open's commission, so the
    # account's real high-water mark (initial cash) is not in the series.
    equity = pd.Series([95.0, 90.0, 99.0])
    metrics = _calc_options_metrics(equity, 100.0, [], bars_per_year=252)

    assert metrics["max_drawdown"] == pytest.approx(-0.10)
    json.dumps(metrics, allow_nan=False)


def test_max_drawdown_seeds_initial_cash_on_a_single_bar() -> None:
    metrics = _calc_options_metrics(pd.Series([90.0]), 100.0, [], bars_per_year=252)

    assert metrics["max_drawdown"] == pytest.approx(-0.10)
    json.dumps(metrics, allow_nan=False)


def test_max_drawdown_stays_zero_on_an_all_up_path() -> None:
    metrics = _calc_options_metrics(
        pd.Series([100.0, 105.0, 110.0]), 100.0, [], bars_per_year=252
    )

    assert metrics["max_drawdown"] == 0.0
    json.dumps(metrics, allow_nan=False)


def test_max_drawdown_falls_back_to_observed_peak_without_valid_initial_cash() -> None:
    metrics = _calc_options_metrics(pd.Series([95.0, 90.0]), 0.0, [], bars_per_year=252)

    assert metrics["max_drawdown"] == pytest.approx(round((90.0 - 95.0) / 95.0, 6))
    json.dumps(metrics, allow_nan=False)


def test_api_distinguishes_undefined_options_ratios_from_corrupt_rows(tmp_path):
    from src.api.run_artifacts import load_backtest_metrics

    path = tmp_path / "artifacts" / "metrics.csv"
    path.parent.mkdir()
    row = _calc_options_metrics(pd.Series([100., 100., 100.]), 100., [], bars_per_year=252)
    pd.DataFrame([row]).to_csv(path, index=False)
    result = load_backtest_metrics(tmp_path)
    assert result.final_value == 100 and result.total_return == 0 and result.trade_count == 0
    assert result.model_dump()["sharpe"] is None
    for field, value in [("annual_return", "inf"), ("sharpe", "NaN"), ("total_return", "-inf")]:
        pd.DataFrame([{**row, field: value}]).to_csv(path, index=False)
        result = load_backtest_metrics(tmp_path)
        assert result.final_value == 100 and result.model_dump()[field] is None
        json.dumps(result.model_dump(), allow_nan=False)
    for field, value in [("sharpe", "broken"), ("final_value", "inf"), ("trade_count", "")]:
        pd.DataFrame([{**row, field: value}]).to_csv(path, index=False)
        assert load_backtest_metrics(tmp_path) is None
    pd.DataFrame([row]).drop(columns=["sharpe"]).to_csv(path, index=False)
    assert load_backtest_metrics(tmp_path) is None
