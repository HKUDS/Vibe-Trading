"""Regression: an oversized tool result must be paged, and any cut declared.

A tool result is capped at ``TOOL_RESULT_LIMIT`` characters and the cut used to
be silent. For a JSON envelope it also lands mid-structure, so the model got a
broken fragment and read the records that survived as the whole answer.
Measured live before this landed:

* ``get_financial_statements("AAPL.US", statement="income", period="quarter")``
  serialized to 28,498 characters for 40 periods and delivered roughly 12 — and
  a parser-level cap of 40 put the other 32 quarters out of reach of any request.
* ``get_sec_filings(ticker="AAPL")`` with no options at all serialized to 12,190
  characters, i.e. the default call already overflowed.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from evals.desk_ab.snapshot import PACK_ACQUISITION, tool_result
from src.config.limits import TOOL_RESULT_LIMIT, truncate_tool_result
from src.tools import etf_holdings_tool, gildata_research_tools, institutional_holdings_tool
from src.tools._result_paging import MIN_RESULT_PAGE_LIMIT, fit_records
from src.tools.etf_holdings_tool import EtfHoldingsTool
from src.tools.financial_statements_tool import FinancialStatementsTool
from src.tools.gildata_research_tools import GetCnMacroSeriesTool
from src.tools.history_data_tool import HistoryDataTool
from src.tools.institutional_holdings_tool import InstitutionalHoldingsTool
from src.tools.sec_filings_tool import SecFilingsTool
from tests import test_etf_holdings_tool as etf_fixtures
from tests import test_institutional_holdings_tool as holdings_fixtures


def _assert_oversized_page(raw):
    if isinstance(raw, str):
        assert len(raw) <= TOOL_RESULT_LIMIT
        raw = json.loads(raw)
    assert raw["ok"] is False
    assert raw["code"] == "page_too_large"
    assert "Narrow the query" in raw["error"]
    assert not {"paging", "_paging", "rows", "data"} & raw.keys()


@pytest.fixture
def oversized_field():
    """Use a record field that by itself exceeds the transport limit."""
    return "宽" * TOOL_RESULT_LIMIT


class TestTruncationNotice:
    """The generic backstop for tools that cannot page."""

    def test_a_short_result_is_untouched(self):
        assert truncate_tool_result("short") == "short"

    def test_a_result_at_the_limit_is_untouched(self):
        exact = "x" * TOOL_RESULT_LIMIT
        assert truncate_tool_result(exact) == exact

    def test_an_oversized_result_still_fits_the_budget(self):
        assert len(truncate_tool_result("x" * 50_000)) <= TOOL_RESULT_LIMIT

    def test_an_oversized_result_says_it_was_cut(self):
        out = truncate_tool_result("x" * 50_000)

        assert "TRUNCATED" in out
        assert "50000" in out

    def test_the_notice_survives_an_absurdly_small_budget(self):
        out = truncate_tool_result("x" * 500, limit=40)

        assert len(out) <= 40
        assert "TRUNCATED" in out


class TestFitRecords:
    """Records are paged whole; a page is never a partial record."""

    def _build(self, page, paging):
        return {"paging": paging, "rows": page}

    def test_everything_fits_in_one_page_when_small(self):
        payload = json.loads(fit_records([{"a": 1}, {"a": 2}], 0, self._build))

        assert payload["paging"]["complete"] is True
        assert payload["paging"]["next_offset"] is None
        assert len(payload["rows"]) == 2

    def test_nonfinite_observations_keep_page_position_and_count_toward_size(self):
        records = [{"v": float("inf")}, {"v": 0, "label": "x" * 100}]
        whole = fit_records(records, 0, self._build)
        page = json.loads(whole)
        assert page["rows"] == [{"v": None}, records[1]]
        assert page["complete"] is False
        assert page["paging"]["complete"] is True
        first = fit_records(records, 0, self._build, limit=len(whole) - 1)
        assert len(first) < len(whole)
        assert json.loads(first)["paging"]["next_offset"] == 1
        assert json.loads(fit_records(records, 1, self._build))["rows"] == records[1:]

    def test_a_large_set_pages_and_reports_the_total(self):
        records = [{"i": i, "pad": "y" * 400} for i in range(100)]

        payload = json.loads(fit_records(records, 0, self._build))

        assert payload["paging"]["total"] == 100
        assert payload["paging"]["complete"] is False
        assert 0 < payload["paging"]["returned"] < 100

    def test_every_page_stays_within_the_budget(self):
        records = [{"i": i, "pad": "y" * 400} for i in range(100)]
        offset, seen, guard = 0, 0, 0
        while True:
            raw = fit_records(records, offset, self._build)
            assert len(raw) <= TOOL_RESULT_LIMIT
            paging = json.loads(raw)["paging"]
            seen += paging["returned"]
            guard += 1
            assert guard < 200
            if paging["complete"]:
                break
            offset = paging["next_offset"]

        assert seen == 100

    def test_records_are_never_split(self):
        records = [{"i": i, "pad": "y" * 400} for i in range(100)]

        rows = json.loads(fit_records(records, 0, self._build))["rows"]

        assert all(set(row) == {"i", "pad"} for row in rows)

    def test_a_wide_record_fits_without_whitespace(self):
        rows = [{f"field_{i}": None for i in range(300)}]
        raw = fit_records(rows, 0, self._build)
        compact = fit_records(rows, 0, self._build, limit=len(raw) - 1)
        assert len(compact) < len(raw)
        assert json.loads(compact)["rows"] == rows

    def test_a_single_oversized_record_stops_paging_at_that_offset(self, oversized_field):
        rows = [{"id": 1}, {"pad": oversized_field}, {"id": 3}]
        first = json.loads(fit_records(rows, 0, self._build))
        assert first["rows"] == [{"id": 1}]
        assert first["paging"]["next_offset"] == 1
        _assert_oversized_page(fit_records(rows, 1, self._build))

    def test_an_oversized_empty_envelope_is_also_a_failure(self, oversized_field):
        _assert_oversized_page(fit_records([], 0, lambda *_: {"wide": oversized_field}))

    def test_minimum_budget_fits_both_error_and_success(self, oversized_field):
        records = [{"pad": oversized_field}]
        default_error = fit_records(records, 0, self._build)
        assert MIN_RESULT_PAGE_LIMIT == len(default_error)
        assert fit_records(records, 0, self._build, limit=MIN_RESULT_PAGE_LIMIT) == default_error
        small_page = fit_records([{"a": 1}], 0, lambda page, _: {"rows": page}, limit=MIN_RESULT_PAGE_LIMIT)
        assert json.loads(small_page) == {"rows": [{"a": 1}]}

    @pytest.mark.parametrize("limit", [25, MIN_RESULT_PAGE_LIMIT - 1])
    def test_undersized_budget_is_a_call_error_before_build(self, limit):
        def build(*_args):
            pytest.fail("A paging builder was called with an unsupported budget")

        with pytest.raises(ValueError, match=f"limit must be at least {MIN_RESULT_PAGE_LIMIT} characters"):
            fit_records([], 0, build, limit=limit)

    def test_max_records_caps_a_page_below_the_budget(self):
        records = [{"i": i} for i in range(100)]

        payload = json.loads(fit_records(records, 0, self._build, max_records=7))

        assert payload["paging"]["returned"] == 7


def _sec_facts(period_count: int) -> dict:
    rows = []
    for i in range(period_count):
        year = 2000 + i // 4
        month = 3 * (i % 4) + 3
        end = f"{year}-{month:02d}-28"
        start = f"{year}-{month - 2:02d}-01"
        rows.append(
            {
                "start": start,
                "end": end,
                "val": 1_000_000 + i,
                "fy": year,
                "fp": f"Q{i % 4 + 1}",
                "form": "10-Q",
                "accn": f"a{i}",
                "filed": f"{year}-{month:02d}-30",
            }
        )
    return {"facts": {"us-gaap": {"Revenues": {"label": "Revenues", "units": {"USD": rows}}}}}


class TestFinancialStatementsPaging:
    """The analyst-facing statement tool must expose its whole history."""

    def _run(self, offset: int, period_count: int = 120):
        with patch(
            "src.tools.financial_statements_tool.cik_for", return_value="0000320193"
        ), patch(
            "src.tools.financial_statements_tool.get_company_facts",
            return_value=_sec_facts(period_count),
        ):
            raw = FinancialStatementsTool().execute(
                code="AAPL.US", statement="income", period="quarter", offset=offset
            )
        return raw, json.loads(raw)

    def test_the_first_page_reports_the_full_period_count(self):
        _, payload = self._run(0)

        assert payload["paging"]["total"] == 120
        assert payload["paging"]["returned"] < 120

    def test_every_page_stays_within_the_budget(self):
        offset, guard = 0, 0
        while True:
            raw, payload = self._run(offset)
            assert len(raw) <= TOOL_RESULT_LIMIT
            guard += 1
            assert guard < 100
            if payload["paging"]["complete"]:
                break
            offset = payload["paging"]["next_offset"]

    def test_paging_reaches_every_period_exactly_once(self):
        offset, ends = 0, []
        while True:
            _, payload = self._run(offset)
            ends.extend(
                row["REPORT_DATE"] for row in payload["data"]["AAPL.US"]["periods"]
            )
            if payload["paging"]["complete"]:
                break
            offset = payload["paging"]["next_offset"]

        assert len(ends) == 120
        assert len(set(ends)) == 120

    def test_a_non_integer_offset_is_rejected(self):
        with patch(
            "src.tools.financial_statements_tool.cik_for", return_value="0000320193"
        ), patch(
            "src.tools.financial_statements_tool.get_company_facts",
            return_value=_sec_facts(8),
        ):
            payload = json.loads(
                FinancialStatementsTool().execute(code="AAPL.US", offset="banana")
            )

        assert payload["ok"] is False

    def test_a_short_history_is_complete_in_one_call(self):
        _, payload = self._run(0, period_count=4)

        assert payload["paging"]["complete"] is True
        assert payload["paging"]["next_offset"] is None

    def test_an_oversized_statement_period_surfaces_the_paging_error(self, oversized_field):
        with patch("src.tools.financial_statements_tool._fetch_sec_statement",
                   return_value={"periods": [{"wide": oversized_field}]}):
            _assert_oversized_page(FinancialStatementsTool().execute(code="AAPL.US"))


def test_live_sec_filing_index_surfaces_the_paging_error(monkeypatch, oversized_field):
    filings = "src.tools.sec_filings_tool"
    monkeypatch.setattr(f"{filings}.cik_for", lambda _: "0000320193")
    monkeypatch.setattr(f"{filings}.get_submissions", lambda _: {})
    monkeypatch.setattr(f"{filings}._parse_filings", lambda *_args, **_kwargs: [{"wide": oversized_field}])
    _assert_oversized_page(SecFilingsTool().execute(ticker="AAPL"))


def test_live_institutional_positions_surface_the_paging_error(monkeypatch, oversized_field):
    xml = holdings_fixtures._info_table([
        {"issuer": oversized_field, "cusip": "123456789", "value": 9_000, "shares": 70},
    ])
    monkeypatch.setattr(institutional_holdings_tool, "_sec_get", holdings_fixtures._router(current=xml))
    _assert_oversized_page(InstitutionalHoldingsTool().execute(manager="0001067983", quarter="2026Q1"))


def test_history_rows_surface_the_paging_error(monkeypatch, oversized_field):
    rows = {
        "rows": [{"symbol": "AAPL.US", "wide": oversized_field}], "provenance": {},
        "total_rows": 1, "offset": 0,
    }
    monkeypatch.setattr("src.data_gateway.history_store.get_history_store",
                        lambda: SimpleNamespace(read=lambda *_: rows))
    _assert_oversized_page(HistoryDataTool().execute(action="rows", job="test-job"))


def test_gildata_rows_surface_the_paging_error(monkeypatch, oversized_field):
    monkeypatch.setattr(GetCnMacroSeriesTool, "check_available", lambda _: True)
    monkeypatch.setattr(gildata_research_tools, "call_srv_tool", lambda *_: {"rows": [{"wide": oversized_field}]})
    _assert_oversized_page(GetCnMacroSeriesTool().execute(query="Find a test release"))


@pytest.mark.parametrize(("market", "mode"), [("US", "lookup"), ("CN", "lookup"),
                                              ("US", "holdings"), ("CN", "holdings")])
def test_etf_modes_surface_the_paging_error(monkeypatch, oversized_field, market, mode):
    etf = etf_holdings_tool
    monkeypatch.setattr(etf, "_US_INDEX_CACHE", None)
    if (market, mode) == ("US", "lookup"):
        def sec_router(url, params=None):
            return etf_fixtures._sec_router(url, params).replace("iShares Core S&P 500 ETF", oversized_field)
        monkeypatch.setattr(etf, "_sec_get_text", sec_router)
        args = {"query": "IVV"}
    elif (market, mode) == ("CN", "lookup"):
        quote = {"data": {**etf_fixtures._QUOTE["data"], "f58": oversized_field}}
        monkeypatch.setattr(etf, "_em_push_json", lambda *_: quote)
        args = {"query": "510050"}
    elif market == "US":
        def sec_router(url, params=None):
            return etf_fixtures._sec_router(url, params).replace("NVIDIA Corp.", oversized_field)
        monkeypatch.setattr(etf, "_sec_get_text", sec_router)
        args = {"symbol": "IVV"}
    else:
        def fund_router(url, params=None, **kwargs):
            return etf_fixtures._em_router(url, params=params, **kwargs).replace(
                etf_fixtures._FUND_NAME, oversized_field,
            )
        monkeypatch.setattr(etf, "_em_get_text", fund_router)
        args = {"symbol": "510300.SH"}
    _assert_oversized_page(EtfHoldingsTool().execute(market=market, mode=mode, **args))


@pytest.mark.parametrize("query", ["market", "sec-index", "sec-document"])
def test_frozen_pack_queries_surface_the_paging_error(oversized_field, query):
    day = "2026-10-06"
    code = "AAPL.US"
    accession = "0000000000-26-000001"
    filing = {"form": "10-K", "filing_date": day, "available_at": day,
              "accession_number": accession, "document_url": "https://www.sec.gov/test"}
    if query == "sec-index":
        filing["wide"] = oversized_field
    evidence = {
        "acquisition": PACK_ACQUISITION,
        "prices": {code: {"1D": {"start_date": day, "end_date": day,
                                "provenance": {"source": "sina", "adjustment": "raw"},
                                "rows": [{"trade_date": day, "wide": oversized_field}]}}},
        "filings": {code: {"10-K": {"cik": "0000320193", "rows": [filing],
                                   "documents": {accession: {"sections": {"": [oversized_field]}}}}}},
    }
    if query == "market":
        tool = "get_market_data"
        arguments = {"codes": [code], "start_date": day, "end_date": day}
    else:
        tool = "get_sec_filings"
        arguments = {"ticker": code}
        if query == "sec-document":
            arguments["accession_number"] = accession
    _assert_oversized_page(tool_result({"evidence": evidence}, tool, arguments))
