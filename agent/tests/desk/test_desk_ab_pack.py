"""Regression checks for the frozen price replay contract."""

import json
from datetime import datetime

import pytest

from evals.desk_ab.snapshot import PACK_ACQUISITION, load_plan, tool_result
from src.data_gateway.calendars import schedule
from src.desk.compute import _merge_market_pages
from src.product.result_artifacts import deliver_tool_result
from src.tools.market_data_tool import MarketDataTool


@pytest.mark.parametrize("single_symbol", [False, True])
def test_price_query_delivers_both_cutoff_closes_and_all_history(tmp_path, monkeypatch, single_symbol):
    case = load_plan()[0][0]
    codes = case["symbols"][:1] if single_symbol else case["symbols"]
    start, end = "2025-10-07", case["day"]
    sessions = schedule("us_equity", start, end)[2]
    dates = list(sessions.index.strftime("%Y-%m-%d"))
    bars = [
        {"trade_date": day, "available_at": close.isoformat(), "open": "221.111",
         "high": "225.491", "low": "220.374", "close": "224.39", "volume": "48293742.0"}
        for day, close in zip(dates, sessions["close"], strict=True)
    ]
    snapshot = {"evidence": {
        "acquisition": PACK_ACQUISITION,
        "prices": {code: {"1D": {
            "start_date": start, "end_date": end, "rows": bars,
            "provenance": {"source": "sina", "adjustment": "raw", "quote_currency": "USD"},
        }} for code in codes},
    }}
    def fail_live(*args, **kwargs):
        raise AssertionError("Frozen replay delegated to the live market reader")

    monkeypatch.setattr(MarketDataTool, "execute", fail_live)
    request = {"codes": codes, "start_date": start, "end_date": end, "interval": "1D", "max_rows": 0}
    pages = []
    offset = 0
    while offset is not None:
        args = {**request, "offset": offset}
        page = tool_result(snapshot, "get_market_data", args)
        # Include the Desk evidence marker and the model-facing delivery step.
        payload = json.dumps({"_desk_evidence": "E123", **page})
        delivered = json.loads(deliver_tool_result(payload, tmp_path, None, tool_name="get_market_data"))
        assert "_result_file" not in delivered
        assert delivered == {"_desk_evidence": "E123", **page}
        paging = page["_paging"]
        assert paging["total"] == len(codes) * len(dates)
        assert paging["returned"] > 0
        next_offset = offset + paging["returned"]
        assert paging["next_offset"] == (next_offset if next_offset < paging["total"] else None)
        if not pages:
            for code in codes:
                assert [row["trade_date"] for row in page[code]] == dates[-2:]
        pages.append((str(offset), page))
        offset = paging["next_offset"]

    # Overlap the first page's tail and both sides of the next history boundary.
    for offset in (pages[1][1]["_paging"]["offset"] - 1, pages[1][1]["_paging"]["offset"] + 1):
        pages.append((f"overlap-{offset}", tool_result(snapshot, "get_market_data", {**request, "offset": offset})))
    merged = _merge_market_pages(pages, datetime.fromisoformat(case["cutoff"]))
    for code in codes:
        assert sorted(row["trade_date"] for row in merged[code]) == dates
