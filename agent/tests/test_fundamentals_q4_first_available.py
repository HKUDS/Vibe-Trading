"""A PIT Q4 estimate is not suppressed by a direct Q4 filed later (#2544).

Point-in-time panels keep each period's first observation. When the 10-K and
the three 10-Qs already allow ``FY - (Q1 + Q2 + Q3)`` before any standalone Q4
fact is filed, that estimate is the period's first observation; a direct Q4
filed a year later as a comparative must not erase it retroactively. A direct
Q4 filed no later than the estimate's inputs still wins, and research mode
keeps preferring the direct figure.
"""

from __future__ import annotations

import pandas as pd
import pytest

from backtest.loaders import fundamentals_loader
from tests.test_fundamentals_pit import _patch_sec


def _span(start, end, filed, value, form="10-Q"):
    return {"start": start, "end": end, "filed": filed, "val": value, "form": form}


# AMD FY2016 (USD millions): Q4 = 4272 - (832 + 1027 + 1307) = 1106.
_FY2016 = [
    _span("2015-12-27", "2016-03-26", "2016-05-01", 832.0),
    _span("2016-03-27", "2016-06-25", "2016-08-01", 1027.0),
    _span("2016-06-26", "2016-09-24", "2016-11-01", 1307.0),
    _span("2015-12-27", "2016-12-31", "2017-02-17", 4272.0, form="10-K"),
]
_FY2017_QUARTERS = [
    _span("2017-01-01", "2017-04-01", "2017-05-01", 984.0),
    _span("2017-04-02", "2017-07-01", "2017-08-01", 1222.0),
    _span("2017-07-02", "2017-09-30", "2017-11-01", 1643.0),
]


def _direct_q4(filed, value=1110.0):
    return _span("2016-09-25", "2016-12-31", filed, value, form="10-K")


def _revenue(monkeypatch, rows, dates, *, freq="quarterly", pit=True):
    _patch_sec(monkeypatch, {"AMD": {"facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}})
    panel = fundamentals_loader.load_fundamental_panel(
        ["AMD"], ["revenue"], dates[0], dates[-1], freq=freq, pit=pit, index=pd.DatetimeIndex(dates)
    )
    return panel["revenue"]["AMD"].tolist()


def test_estimate_available_before_a_late_direct_q4_is_kept(monkeypatch):
    rows = [*_FY2016, _direct_q4("2018-02-27")]
    assert _revenue(monkeypatch, rows, ["2017-02-16", "2017-02-21"]) == [1307.0, 1106.0]


def test_ttm_uses_the_estimate_until_the_late_direct_q4(monkeypatch):
    rows = [*_FY2016, *_FY2017_QUARTERS, _direct_q4("2018-02-27")]
    got = _revenue(monkeypatch, rows, ["2017-11-02"], freq="ttm")
    assert got == [pytest.approx(1106.0 + 984.0 + 1222.0 + 1643.0)]


def test_a_direct_q4_filed_with_the_10k_wins(monkeypatch):
    rows = [*_FY2016, _direct_q4("2017-02-17")]
    assert _revenue(monkeypatch, rows, ["2017-02-21"]) == [1110.0]


def test_research_mode_keeps_the_direct_q4(monkeypatch):
    rows = [*_FY2016, _direct_q4("2018-02-27")]
    assert _revenue(monkeypatch, rows, ["2017-02-21", "2018-02-28"], pit=False) == [1307.0, 1110.0]
