"""Attribution binds the verified ledger, including dividends and cash flows."""

from hashlib import sha256
import json

import pytest

from src.portfolio.service import PortfolioService
from .test_basket_corporate_audit import setup
from .test_research_panel import put


def test_basket_attribution_links_actual_nav_without_creating_accounts(store, project):
    idea, config, days = setup(store, project)
    config["flows"] = [dict(id="fund", day=days[4], amount_usd=1000.0)]
    revision = put(store, idea, "basket-replay", **config, through=days[-1])
    saved = json.loads(store.get_revision(revision).content)
    path = store.project_dir(idea.project_id) / "simulation" / (saved["result"]["key"] + ".db")
    before = sha256(path.read_bytes()).hexdigest()
    terms = dict(benchmark="SPY.US", currency="USD", source="test benchmark",
                 basket=dict(idea=idea.idea_id, revision=revision),
                 benchmark_closes=[dict(day=d, close=100.0 + i) for i, d in enumerate(days)])
    preview = PortfolioService().review(dict(relative={k: v for k, v in terms.items() if k != "benchmark_closes"}))["relative"]
    assert preview["status"] == "needs_benchmark" and preview["start"] == days[0] and preview["end"] == days[-1]
    assert preview["checkpoints"] == 8 and "portfolio_return" not in preview
    result = PortfolioService().review(dict(relative=terms))["relative"]
    assert result["scope"] == "basket" and result["account"] == saved["result"]["account"]
    assert result["panel"] == config["panel"]
    assert result["checkpoints"] == 8 and result["periods"] == 7
    assert result["closing_nav_usd"] == saved["result"]["rows"][-1]["nav"]
    assert result["allocation"] + result["selection"] + result["interaction"] + result["ledger_residual"] == pytest.approx(
        result["active_return"], abs=1e-10)
    assert sum(v["total"] for v in result["sectors"]) == pytest.approx(
        result["allocation"] + result["selection"] + result["interaction"])
    assert result["ledger_residual"] > 0  # The dividend is observed in NAV, not the flat price holding view.
    assert any(r["flow_usd"] == 1000.0 for r in result["rows"])
    assert result["portfolio_return"] < 0.01  # The deposit is not counted as investment performance.
    assert "corporate_action_coverage_not_established" in result["uncovered"]
    assert sha256(path.read_bytes()).hexdigest() == before
    with pytest.raises(ValueError, match="every saved basket close"):
        PortfolioService().review(dict(relative=dict(terms, benchmark_closes=terms["benchmark_closes"][1:])))
    with pytest.raises(ValueError, match="distinct"):
        PortfolioService().review(dict(relative=dict(terms, benchmark_closes=terms["benchmark_closes"] * 2)))
    with pytest.raises(ValueError, match="one USD basket"):
        PortfolioService().review(dict(relative=dict(terms, version="unrelated")))
    stranger = store.create_idea(project.project_id, kind="strategy", title="Other", source="user", universe="US", instruments=["DEMO.US"])
    with pytest.raises(ValueError):
        PortfolioService().review(dict(relative=dict(terms, basket=dict(idea=stranger.idea_id, revision=revision))))
    assert sha256(path.read_bytes()).hexdigest() == before
