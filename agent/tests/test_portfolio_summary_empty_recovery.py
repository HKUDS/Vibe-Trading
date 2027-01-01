"""Keep broker-empty recovery distinct from access to explicitly chosen Paper books."""

import json
from types import SimpleNamespace

from src.tools.portfolio_tool import PortfolioSummaryTool


def test_broker_empty_explains_paper_without_reading_any_paper_balance(monkeypatch):
    from src.portfolio import paper_book, service
    from src.paper import service as paper

    def forbidden(*args, **kwargs):
        raise AssertionError("broker-empty discovery must not read Paper financial data")

    monkeypatch.setattr(service, "PortfolioService", lambda: SimpleNamespace(analysis_context=lambda **kwargs: None))
    monkeypatch.setattr(paper_book, "capture", forbidden)
    monkeypatch.setattr(paper, "read", forbidden)
    result = json.loads(PortfolioSummaryTool().execute())
    assert result["status"] == "empty"
    assert "broker/import" in result["message"]
    assert "review={paper_account: selected_id}" in result["message"]
    assert "No account creation" in result["message"]
    assert not {"accounts", "holdings", "book", "positions"}.intersection(result)
    unknown = json.loads(PortfolioSummaryTool().execute(snapshot_id="paper-derived-id"))
    assert unknown["status"] == "error" and unknown["error_code"] == "snapshot_not_found"
    assert "review.snapshot_id" in unknown["message"]
