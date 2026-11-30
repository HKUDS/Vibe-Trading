"""Tool ingestion must preserve gaps before the risk engine sees prices."""

import json
import pandas as pd
import pytest
from backtest.risk_xray import compute_risk_xray
from src.tools.portfolio_risk_tool import PortfolioRiskXrayTool


@pytest.mark.parametrize("bad_close", [None, "invalid", "missing"])
def test_risk_tool_preserves_invalid_price_dates(bad_close):
    dates = pd.bdate_range("2026-01-01", periods=40)
    values = [100.0 + i + (i % 3) for i in range(40)]
    records = [{"date": str(date.date()), "close": value} for date, value in zip(dates, values)]
    if bad_close == "missing":
        del records[20]["close"]
    else:
        records[20]["close"] = bad_close
    expected_values = values.copy()
    expected_values[20] = float("nan")
    expected = compute_risk_xray(pd.DataFrame({"AAA": expected_values}, index=dates), {"AAA": 1.0})
    tool = PortfolioRiskXrayTool(data_fetcher=lambda **kwargs: {"AAA": records})
    actual = json.loads(tool.execute(symbols=["AAA"], start_date="2026-01-01", end_date="2026-04-01"))
    assert actual["status"] == "ok", actual
    assert actual["data"]["inputs"]["return_observations"] == 37
    assert actual["data"]["volatility"] == pytest.approx(expected["volatility"])


@pytest.mark.parametrize(
    "watch_has_prices", [True, False], ids=["alternate-bars", "unavailable"]
)
@pytest.mark.parametrize(
    "held_weights", [{"A": 1.0}, {"A": 1.5, "B": -0.5}], ids=["long", "hedged"]
)
def test_unheld_symbol_does_not_change_risk_sample(held_weights, watch_has_prices):
    dates = pd.bdate_range("2026-01-01", periods=64).strftime("%Y-%m-%d")
    quotes = {
        "A": [{"date": date, "close": 100 + i + i % 3} for i, date in enumerate(dates)],
        "B": [{"date": date, "close": 150 - i + i % 5} for i, date in enumerate(dates)],
    }
    if watch_has_prices:
        quotes["WATCH"] = [
            {"date": date, "close": 80 + i} for i, date in enumerate(dates[::2])
        ]
    fetched = []

    def fetch(*, codes, **kwargs):
        fetched.append(list(codes))
        return {
            **{symbol: quotes[symbol] for symbol in codes if symbol in quotes},
            "_unresolved": [symbol for symbol in codes if symbol not in quotes],
        }

    tool = PortfolioRiskXrayTool(data_fetcher=fetch)
    symbols = list(held_weights)
    window = {"start_date": dates[0], "end_date": dates[-1]}
    baseline = json.loads(tool.execute(symbols=symbols, weights=held_weights, **window))
    actual = json.loads(
        tool.execute(
            symbols=[*symbols, "WATCH"],
            weights={**held_weights, "WATCH": -0.0},
            **window,
        )
    )
    assert baseline["status"] == "ok", baseline
    assert baseline["data"]["inputs"]["return_observations"] == 63
    assert baseline["meta"]["excluded_zero_weight_symbols"] == []
    assert actual["data"] == baseline["data"]
    assert actual["meta"] == {
        **baseline["meta"],
        "excluded_zero_weight_symbols": ["WATCH"],
    }
    assert fetched == [symbols, symbols]


def test_zero_weight_exclusion_is_reported_even_when_symbol_is_unavailable():
    dates = pd.bdate_range("2026-01-01", periods=40).strftime("%Y-%m-%d")
    fetched = []

    def fetch(*, codes, **kwargs):
        fetched.append(list(codes))
        return {
            "A": [{"date": date, "close": 100 + i} for i, date in enumerate(dates)],
            "_unresolved": [symbol for symbol in codes if symbol != "A"],
        }

    tool = PortfolioRiskXrayTool(data_fetcher=fetch)
    actual = json.loads(
        tool.execute(
            symbols=["A", "TYPO"],
            weights={"A": 1.0, "TYPO": 0.0},
            start_date=dates[0],
            end_date=dates[-1],
        )
    )

    assert actual["status"] == "ok", actual
    assert actual["data"]["inputs"]["symbols"] == ["A"]
    assert actual["data"]["skipped"] == []
    assert actual["meta"]["unresolved_symbols"] == []
    assert actual["meta"]["excluded_zero_weight_symbols"] == ["TYPO"]
    assert fetched == [["A"]]


def test_risk_tool_rejects_an_all_zero_basket_before_fetch():
    tool = PortfolioRiskXrayTool(
        data_fetcher=lambda **kwargs: pytest.fail("there are no positions to fetch")
    )
    actual = json.loads(tool.execute(symbols=["A", "B"], weights={"A": 0.0, "B": -0.0}))
    assert actual["status"] == "error"
    assert "nonzero position" in actual["error"]
