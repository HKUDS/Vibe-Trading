"""Source capability gaps stay distinct from permissions and independent marks."""

import json
import pandas as pd

from src.portfolio.review_market import CloseCheck, close_check


def test_raw_capability_gap_does_not_discard_its_reason_or_invent_a_second_source(monkeypatch):
    def fetch(**kwargs):
        if kwargs["source"] == "yfinance":
            return dict(_unresolved=["SPY.US"], _diagnostics={"SPY.US": dict(
                attempts=[dict(source="yfinance", reason="adjustment_unsupported")],
                recovery="This adapter cannot serve raw bars; choose a genuinely compatible independent source.")})
        return {"SPY.US": pd.DataFrame([dict(close=740.23)], index=pd.to_datetime(["2026-12-24"])),
                "_provenance": {"SPY.US": dict(source="sina", quote_currency="USD", adjustment="raw", fallback_used=False)}}
    monkeypatch.setattr("src.market_data.fetch_market_data", fetch)
    result = close_check(CloseCheck.model_validate_json(json.dumps(dict(
        symbol="SPY.US", currency="USD", day="2026-12-24", sources=["yfinance", "sina"]))))
    assert result["missing"] == ["yfinance"] and result["difference"] is None
    assert result["source_gaps"]["yfinance"]["attempts"][0]["reason"] == "adjustment_unsupported"
    assert result["rows"][0]["source"] == "sina" and result["conflicts"] == ["second_source"]
