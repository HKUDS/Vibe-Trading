"""SEC figures in different currencies are never combined (#2542, #2545).

Company Facts keeps each fact under its unit (``USD``, ``EUR`` ...). A filer
that changes reporting currency leaves earlier quarters in one currency and
the full year in another; subtracting, summing or dividing across them yields a
number in no currency at all. Such a result is an unavailable observation that
stops forward filling at the date it would have been filed, while reported
levels stay as filed.
"""

from __future__ import annotations

import pandas as pd
import pytest

from backtest.loaders import fundamentals_loader
from tests.test_fundamentals_pit import _patch_sec


def _span(start: str, end: str, filed: str, value: float, form: str = "10-Q") -> dict[str, object]:
    return {"start": start, "end": end, "filed": filed, "val": value, "form": form}


def _instant(end: str, filed: str, value: float) -> dict[str, object]:
    return {"end": end, "filed": filed, "val": value, "form": "10-K"}


def _load(monkeypatch, units_by_concept, fields, dates, freq):
    facts = {"facts": {"us-gaap": {c: {"units": u} for c, u in units_by_concept.items()}}}
    _patch_sec(monkeypatch, {"AAA": facts})
    index = pd.DatetimeIndex(dates)
    panel = fundamentals_loader.load_fundamental_panel(
        ["AAA"], fields, dates[0], dates[-1], freq=freq, index=index
    )
    return {field: panel[field]["AAA"].tolist() for field in fields}


# Quarters filed in EUR, the full year and the next quarter in USD.
_SWITCH = {
    "Revenues": {
        "EUR": [
            _span("2013-01-01", "2013-03-31", "2013-05-01", 200.0),
            _span("2013-04-01", "2013-06-30", "2013-08-01", 210.0),
            _span("2013-07-01", "2013-09-30", "2013-11-01", 220.0),
        ],
        "USD": [
            _span("2013-01-01", "2013-12-31", "2014-02-20", 1100.0, form="10-K"),
            _span("2014-01-01", "2014-03-31", "2014-05-01", 300.0),
        ],
    }
}


def test_q4_is_not_derived_across_currencies_and_stops_the_carry(monkeypatch):
    got = _load(monkeypatch, _SWITCH, ["revenue"], ["2014-02-19", "2014-02-21"], "quarterly")
    # Q3 (EUR 220) is visible until the 10-K; USD 1100 - EUR 630 is not a Q4.
    assert got["revenue"][0] == 220.0
    assert pd.isna(got["revenue"][1])


def test_ttm_does_not_sum_across_currencies(monkeypatch):
    units = {
        "Revenues": {
            "EUR": [
                _span("2012-04-01", "2012-06-30", "2012-08-01", 190.0),
                _span("2012-07-01", "2012-09-30", "2012-11-01", 195.0),
                _span("2012-10-01", "2012-12-31", "2013-02-20", 198.0, form="10-K"),
                _span("2013-01-01", "2013-03-31", "2013-05-01", 200.0),
            ],
            "USD": [_span("2013-04-01", "2013-06-30", "2013-08-01", 280.0)],
        }
    }
    got = _load(monkeypatch, units, ["revenue"], ["2013-07-31", "2013-08-01"], "ttm")
    assert got["revenue"][0] == pytest.approx(783.0)
    assert pd.isna(got["revenue"][1])


def test_ttm_over_an_underivable_q4_is_unavailable(monkeypatch):
    got = _load(monkeypatch, _SWITCH, ["revenue"], ["2014-05-02"], "ttm")
    assert pd.isna(got["revenue"][0])


def test_growth_across_a_currency_change_is_unavailable_but_levels_stay(monkeypatch):
    units = {
        "Revenues": {
            "EUR": [
                _span("2011-01-01", "2011-12-31", "2012-02-21", 800.0, form="10-K"),
                _span("2012-01-01", "2012-12-31", "2013-02-20", 834.0, form="10-K"),
            ],
            "USD": [_span("2013-01-01", "2013-12-31", "2014-02-21", 1088.0, form="10-K")],
        }
    }
    got = _load(
        monkeypatch,
        units,
        ["revenue", "revenue_growth"],
        ["2013-02-25", "2014-02-20", "2014-02-21"],
        "annual",
    )
    assert got["revenue"] == [834.0, 834.0, 1088.0]
    assert got["revenue_growth"][0] == pytest.approx(834.0 / 800.0 - 1)
    assert got["revenue_growth"][1] == pytest.approx(0.0)
    assert pd.isna(got["revenue_growth"][2])


def test_ratios_and_gross_profit_need_one_currency(monkeypatch):
    units = {
        "NetIncomeLoss": {"USD": [_span("2013-01-01", "2013-12-31", "2014-02-21", 50.0, form="10-K")]},
        "Assets": {"EUR": [_instant("2013-12-31", "2014-02-21", 1000.0)]},
        "Revenues": {"USD": [_span("2013-01-01", "2013-12-31", "2014-02-21", 400.0, form="10-K")]},
        "CostOfRevenue": {"EUR": [_span("2013-01-01", "2013-12-31", "2014-02-21", 300.0, form="10-K")]},
    }
    got = _load(monkeypatch, units, ["roa", "gross_profit"], ["2014-02-21"], "annual")
    assert pd.isna(got["roa"][0])
    assert pd.isna(got["gross_profit"][0])


def test_one_currency_still_computes(monkeypatch):
    units = {
        "NetIncomeLoss": {"EUR": [_span("2013-01-01", "2013-12-31", "2014-02-21", 50.0, form="10-K")]},
        "Assets": {"EUR": [_instant("2013-12-31", "2014-02-21", 1000.0)]},
        "Revenues": {"EUR": [_span("2013-01-01", "2013-12-31", "2014-02-21", 400.0, form="10-K")]},
        "CostOfRevenue": {"EUR": [_span("2013-01-01", "2013-12-31", "2014-02-21", 300.0, form="10-K")]},
    }
    got = _load(
        monkeypatch, units, ["roa", "gross_profit", "gross_profitability"], ["2014-02-21"], "annual"
    )
    assert got["roa"] == [pytest.approx(0.05)]
    assert got["gross_profit"] == [100.0]
    assert got["gross_profitability"] == [pytest.approx(0.1)]
