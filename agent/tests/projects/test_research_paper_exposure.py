"""Research evidence uses the selected Paper valuation without mutating its ledger."""

from datetime import UTC, datetime
from hashlib import sha256

import pytest

from src.paper.ledger import Ledger
from src.portfolio.service import PortfolioService
from src.projects.store import now_iso
from .test_review_workflows import create, material, save


def paper_book(home):
    path = home / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        account = ledger.create("Evidence check", "USD", 500, datetime(2026, 1, 2, tzinfo=UTC),
                                request_id="research-paper", automatic=False)
        with ledger.transaction() as db:
            for symbol in ("MSFT.US", "NOW.US"):
                db.execute("INSERT INTO symbols VALUES (?, 'us', 'USD', NULL, 0)", (symbol,))
                db.execute("INSERT INTO positions(account_id,symbol,market,currency,qty,available_qty,avg_cost) "
                           "VALUES(?,?,'us','USD',5,5,'10')", (account, symbol))
    marks = dict(at="2026-12-26T23:00Z", source="test scenario", prices={"MSFT.US": 100, "NOW.US": 80})
    return path, account, marks


def test_relationship_keeps_unknown_validity_and_matches_paper_counterparty(store, project, home):
    path, account, marks = paper_book(home)
    before = sha256(path.read_bytes()).hexdigest()
    idea = create(store, project, "MSFT.US")
    source = material(store, idea, "Client One is a customer.")["revision"]
    link = dict(revision=source, supplier="MSFT.US", customer="NOW.US", name="Client One",
                quote="Client One is a customer.")
    inputs = dict(instrument="MSFT.US", as_of=now_iso(), links=[link],
                  paper_account=account, paper_marks=marks)
    result = save(store, idea, "supply-links", **inputs)["document"]["result"]
    assert result["snapshot_id"].startswith("paper-") and result["paper_account"] == account
    assert result["rows"][0]["direct"] == ["US:MSFT"]
    assert result["rows"][0]["active"] is None and result["rows"][0]["holdings"] is None
    assert result["rows"][0]["potential_holdings"] == ["US:NOW"]
    assert result["rows"][0]["percent"] is None
    assert sha256(path.read_bytes()).hexdigest() == before
    with pytest.raises(ValueError, match="changed"):
        save(store, idea, "supply-links", **dict(inputs, snapshot_id=result["snapshot_id"],
            paper_marks=dict(marks, prices={"MSFT.US": 101, "NOW.US": 80})))
    with pytest.raises(ValueError, match="requires a Paper account"):
        save(store, idea, "supply-links", **dict(inputs, paper_account=None))


def test_impact_binds_the_readonly_account_snapshot_and_refuses_stale_prices(store, project, home):
    path, account, marks = paper_book(home)
    before = sha256(path.read_bytes()).hexdigest()
    idea = create(store, project, "MSFT.US")
    ref = material(store, idea, "Demand increased.")["revision"]
    inputs = dict(instrument="MSFT.US", as_of=now_iso(), revisions=[ref], logic="all",
                  tests=[dict(metric="filing", op="ge", value=1)], paper_account=account, paper_marks=marks)
    result = save(store, idea, "evidence-impact", **inputs)["preview"]
    snap = result["portfolio"]["snapshot_id"]
    assert result["portfolio"]["mode"] == "read_only" and result["portfolio"]["paper_account"] == account
    assert result["holdings"][0]["symbol"] == "MSFT.US" and not result["authority"]
    assert result["indirect"] == [] and not result["residual"]
    repeated = save(store, idea, "evidence-impact", **dict(inputs, snapshot_id=snap))["preview"]
    assert repeated["portfolio"] == result["portfolio"]
    assert repeated["key"] == result["key"]
    with pytest.raises(ValueError, match="changed"):
        save(store, idea, "evidence-impact", **dict(inputs, snapshot_id=snap,
            paper_marks=dict(marks, prices={"MSFT.US": 101, "NOW.US": 80})))
    changed = save(store, idea, "evidence-impact", **dict(inputs,
        paper_marks=dict(marks, prices={"MSFT.US": 101, "NOW.US": 80})))["preview"]
    assert changed["key"] != result["key"]
    assert sha256(path.read_bytes()).hexdigest() == before
    assert PortfolioService().review(dict(paper_account=account, paper_marks=marks))["snapshot_id"] == snap
