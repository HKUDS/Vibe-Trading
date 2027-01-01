"""Separate linked peer and factor views based on verified close-to-close returns."""

import numpy as np
import pytest

from src.portfolio.service import PortfolioService
from .test_basket_corporate_audit import setup
from .test_research_panel import put


def test_peer_and_factor_views_do_not_count_the_reference_twice(store, project):
    idea, cfg, days = setup(store, project)
    rev = put(store, idea, "basket-replay", **cfg, through=days[-1])
    closes = [100., 96., 97., 101., 104., 98., 102., 105.]
    tag = dict(symbol="DEMO.US", sector="SIC 73", as_of=days[0], source="prior filing")
    spread = dict(name="small", long_symbol="IWM.US", short_symbol="SPY.US", source="quotes",
                  quotes=[dict(day=d, long_close=100. + i, short_close=v)
                          for i, (d, v) in enumerate(zip(days, closes))])
    inputs = dict(benchmark="SPY.US", currency="USD", source="test", benchmark_source="quotes",
                  basket=dict(idea=idea.idea_id, revision=rev), sector_tags=[tag],
                  benchmark_closes=[dict(day=d, close=v) for d, v in zip(days, closes)],
                  market_model=True, spreads=[spread])

    def report(**changes):
        return PortfolioService().review(dict(relative=dict(inputs, **changes)))["relative"]

    result = report()
    peer, model = result["peer_view"], result["realized_view"]
    assert sum(peer[k] for k in ("allocation", "selection", "interaction", "benchmark_gap",
                                  "ledger_residual")) == pytest.approx(result["active_return"])
    assert peer["ledger_residual"] > 0
    assert model["specific"] + sum(r["effect"] for r in model["factors"]) == pytest.approx(result["active_return"])
    assert model["specific_share"] + sum(r["variance_share"] for r in model["factors"]) == pytest.approx(1.)
    assert model["realized_daily_risk"] == pytest.approx(
        np.std([r["portfolio_return"] - r["benchmark_return"] for r in result["rows"]], ddof=1))
    with pytest.raises(ValueError, match="dated sector"):
        report(sector_tags=[dict(tag, as_of=days[1])])
    with pytest.raises(ValueError, match="dated sector"):
        report(sector_tags=[tag, tag])
    with pytest.raises(ValueError, match="every basket date"):
        report(spreads=[dict(spread, quotes=spread["quotes"][:-1])])
    with pytest.raises(ValueError, match="benchmark closes"):
        report(spreads=[dict(spread, quotes=[dict(q, short_close=10.) for q in spread["quotes"]])])
    with pytest.raises(ValueError, match="independent daily"):
        report(spreads=[spread, dict(spread, name="copy")])
