"""Final-quarter arithmetic retains both dated, comparable source statements."""

from copy import deepcopy
from types import SimpleNamespace

from src.projects.inquiry import _quarter_pair


def facts(currency="USD"):
    from decimal import Decimal

    rows = {}
    for end, revision, sales, profit, at in [
        ("2025-09-30", "annual-r1", 1200, 540, "2025-11-01T20:00Z"),
        ("2025-06-30", "interim-r1", 900, 420, "2025-08-01T20:00Z"),
    ]:
        for metric, value, definition in [("revenue", sales, "us-gaap:Revenues"),
                                           ("gross_profit", profit, "us-gaap:GrossProfit")]:
            rows[(metric, "duration", "2024-10-01", end, "consolidated")] = dict(
                metric=metric, period_start="2024-10-01", period_end=end, normalized=Decimal(value),
                currency=currency, dimension="money", definition=definition, issue=None,
                revision=revision, source_id=revision, source=dict(url="https://example.test/" + revision,
                                                                 available_at=at))
    return rows


def test_final_quarter_preserves_four_components_and_exact_arithmetic():
    rows = facts()
    original = deepcopy(rows)
    pair = _quarter_pair(rows, SimpleNamespace(start="2025-07-01", end="2025-09-30"), "consolidated")
    assert [p["normalized"] for p in pair] == [120, 300]
    assert {c["revision"] for c in pair[0]["components"]} == {"annual-r1", "interim-r1"}
    assert len(pair[0]["components"]) == 4 and pair[0]["source"]["available_at"] == "2025-11-01T20:00Z"
    assert rows == original


def test_final_quarter_refuses_unavailable_currency_scope_and_statement_mismatch():
    w = SimpleNamespace(start="2025-07-01", end="2025-09-30")
    for field, change in [("currency", "EUR"), ("issue", "not_visible"),
                          ("definition", "IFRS"), ("source_id", "another-statement")]:
        rows = facts()
        rows[("gross_profit", "duration", "2024-10-01", "2025-06-30", "consolidated")][field] = change
        assert _quarter_pair(rows, w, "consolidated") is None
    assert _quarter_pair(facts(), w, "segment") is None
    assert _quarter_pair(facts(), SimpleNamespace(start="2025-04-01", end="2025-09-30"), "consolidated") is None


def test_explicit_flow_derivation_keeps_latest_restatement_and_prior_basis():
    rows = facts()
    annual = rows[("gross_profit", "duration", "2024-10-01", "2025-09-30", "consolidated")]
    annual.update(normalized=annual["normalized"] + 30, revision="annual-r2", source_id="annual-r2",
                  source=dict(url="https://example.test/annual-r2", available_at="2025-11-10T20:00Z"))
    sales = rows[("revenue", "duration", "2024-10-01", "2025-09-30", "consolidated")]
    sales.update(revision="annual-r2", source_id="annual-r2", source=annual["source"])
    pair = _quarter_pair(rows, SimpleNamespace(start="2025-07-01", end="2025-09-30"), "consolidated")
    assert pair[0]["normalized"] == 150
    assert {c["revision"] for c in pair[0]["components"]} == {"annual-r2", "interim-r1"}
