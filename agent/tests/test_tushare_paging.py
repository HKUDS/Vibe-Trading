"""Tushare daily endpoints are paged back to the start date (#2503)."""

from __future__ import annotations

import pandas as pd
import pytest

import backtest.loaders.tushare as T

DAYS = pd.bdate_range("2013-01-04", "2024-12-31")


def _capped(rows: pd.DataFrame, cap: int) -> pd.DataFrame:
    return rows.sort_values("trade_date", ascending=False).head(cap).reset_index(drop=True)


class _Api:
    """Applies each endpoint's documented row cap, newest rows first."""

    def __init__(self, fail_on_page: int | None = None):
        self.calls: list[tuple[str, str, str]] = []
        self.fail_on_page = fail_on_page

    def _rows(self, name, start_date, end_date, cap, **cols):
        self.calls.append((name, start_date, end_date))
        if self.fail_on_page is not None and len(self.calls) == self.fail_on_page:
            raise RuntimeError("network down")
        d = DAYS[(DAYS >= start_date) & (DAYS <= end_date)]
        return _capped(pd.DataFrame({"trade_date": d.strftime("%Y%m%d"), **cols}), cap)

    def fund_daily(self, ts_code, start_date, end_date):
        return self._rows("fund_daily", start_date, end_date, 2000,
                          open=1.0, high=1.0, low=1.0, close=1.0, vol=1.0)

    def fund_adj(self, ts_code, start_date, end_date):
        return self._rows("fund_adj", start_date, end_date, 2000, adj_factor=1.0)

    def daily(self, ts_code, start_date, end_date):
        return self._rows("daily", start_date, end_date, 6000,
                          open=1.0, high=1.0, low=1.0, close=1.0, vol=1.0)

    def adj_factor(self, ts_code, start_date, end_date):
        return self._rows("adj_factor", start_date, end_date, 6000, adj_factor=1.0)


def _loader(api) -> T.DataLoader:
    loader = T.DataLoader.__new__(T.DataLoader)
    loader.api = api
    return loader


def test_long_etf_range_is_fetched_whole():
    api = _Api()
    frame = _loader(api).fetch(["510300.SH"], "2013-01-04", "2024-12-31")["510300.SH"]
    assert len(frame) == len(DAYS)
    assert frame.index[0] == DAYS[0]
    assert frame.index[-1] == DAYS[-1]
    assert [name for name, *_ in api.calls].count("fund_daily") == 2
    assert [name for name, *_ in api.calls].count("fund_adj") == 2


def test_a_range_within_one_page_makes_one_call():
    api = _Api()
    frame = _loader(api).fetch(["600000.SH"], "2013-01-04", "2024-12-31")["600000.SH"]
    assert len(frame) == len(DAYS)
    assert [name for name, *_ in api.calls] == ["daily", "adj_factor"]


def test_a_failed_follow_up_page_drops_the_symbol_instead_of_shortening_it():
    api = _Api(fail_on_page=2)
    assert _loader(api).fetch(["510300.SH"], "2013-01-04", "2024-12-31") == {}


def test_pages_stop_at_the_start_date():
    api = _Api()
    frame = T._fetch_pages(api.fund_daily, ts_code="510300.SH", start_date="20160104", end_date="20241231")
    assert frame["trade_date"].min() == "20160104"
    assert frame["trade_date"].is_unique
    for _, start, end in api.calls:
        assert start == "20160104" and end >= start


@pytest.mark.parametrize("empty", [None, pd.DataFrame()])
def test_an_empty_first_page_is_returned_as_is(empty):
    out = T._fetch_pages(lambda **kw: empty, ts_code="X", start_date="20200101", end_date="20201231")
    assert out is empty
