"""Project execution review reads the full original ledger without rebooking."""

from hashlib import sha256
import json
import sqlite3

import pytest

from src.portfolio.service import PortfolioService
from .test_basket_corporate_audit import setup
from .test_research_panel import put


def test_basket_execution_and_journal_use_original_ids_and_keep_missing_exit(store, project):
    idea, config, days = setup(store, project, days=8)
    revision = put(store, idea, "basket-replay", **config, through=days[-1])
    result = json.loads(store.get_revision(revision).content)["result"]
    path = store.project_dir(idea.project_id) / "simulation" / (result["key"] + ".db")
    before = sha256(path.read_bytes()).hexdigest()
    pin = dict(idea=idea.idea_id, revision=revision)
    request = dict(execution=dict(basket=pin), journal=dict(
        basket=pin, symbol="DEMO.US", currency="USD", source="project_basket"))
    reviewed = PortfolioService().review(request)
    execution, journal = reviewed["execution"], reviewed["journal"]
    proof = execution["basket_evidence"]
    assert proof["sessions"] == 8 and proof["start"] == days[0]
    assert proof["original_fills"] and proof["original_orders"]
    assert proof["account"] == result["account"] and proof["scope"] == "historical_replay"
    assert proof["project"] == idea.project_id and proof["traded_symbols"] == ["DEMO.US"]
    assert proof["rules"] == [r["revision"] for r in config["rules"]]
    assert len(proof["decisions"]) == 8 and proof["order_ids"]
    assert execution["first"] is None and execution["resend"] is False
    assert all(r["state"] == "matched" for r in execution["rows"] if r["stage"] in ("order", "fill"))
    assert all(r["state"] == "unknown" for r in execution["rows"] if r["stage"] == "target")
    assert journal["basket_evidence"]["fill_ids"] == proof["fill_ids"]
    assert journal["source"] == "project_basket"
    assert journal["rule"] is None and all(r["reason"] == "no_rule" for r in journal["rows"])
    assert journal["cost_reconciliation"]["fee_residual"] == pytest.approx(0)
    assert set(r["lot"] for r in journal["open_lots"]) <= set(proof["fill_ids"])
    assert sha256(path.read_bytes()).hexdigest() == before
    with pytest.raises(ValueError, match="replacement execution"):
        PortfolioService().review(dict(execution=dict(basket=pin, use_import=True)))
    with pytest.raises(ValueError, match="replacement fills"):
        PortfolioService().review(dict(journal=dict(request["journal"], bars=[dict(
            day=days[0], high=100.0, low=100.0, close=100.0)])))
    with pytest.raises(ValueError, match="journal_listing|without replacement"):
        PortfolioService().review(dict(journal=dict(request["journal"], currency="EUR")))
    with pytest.raises(ValueError, match="frozen basket cutoff"):
        PortfolioService().review(dict(journal=dict(request["journal"], end="2099-01-01")))
    stranger = store.create_idea(project.project_id, kind="strategy", title="Unrelated", source="user",
                                 universe="US", instruments=["DEMO.US"])
    with pytest.raises(ValueError):
        PortfolioService().review(dict(execution=dict(basket=dict(pin, idea=stranger.idea_id))))
    assert sha256(path.read_bytes()).hexdigest() == before

    # A corrupted actual fill must be exposed against the saved opening price.
    # It is not repaired or copied back into the frozen checkpoint.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE fills SET price='99.00' WHERE id=?", (proof["fill_ids"][0],))
    changed = PortfolioService().review(dict(execution=dict(basket=pin)))["execution"]
    assert changed["first"]["stage"] == "fill" and "price" in changed["first"]["differences"]
