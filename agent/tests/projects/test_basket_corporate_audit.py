"""The read-only audit distinguishes accrued rights from paid cash by source."""

from hashlib import sha256
import json

import pytest

from src.projects.basket import audit
from .test_research_panel import freeze, put, sample, strategy


def setup(store, project, days=8, events=1):
    st = strategy(store, project)
    records = sample(1, days)
    for row in records:
        if row["kind"] == "bar":
            row.update(open=100.0, high=100.0, low=100.0, close=100.0)
    dates = sorted({r["day"] for r in records if r["kind"] == "bar"})
    panel = freeze(store, st, records)
    rules = [put(store, st, "panel-rule", panel=panel, text="fixed scope", weight=w,
                 tests=[dict(metric="member", op="eq", value=1)]) for w in (0.3, 0.4)]
    config = dict(panel=panel, rules=[dict(revision=r, share=0.5, top_n=1, rank_by="close") for r in rules],
                  cash=10000.0, participation=1.0,
                  dividends=[dict(symbol="DEMO.US", source=f"issuer:{i}", day=dates[2 + 2 * i],
                                  pay=dates[3 + 2 * i], amount=0.83) for i in range(events)])
    return st, config, dates


def test_dividend_audit_exposes_accrual_and_payment_without_modifying_ledger(store, project):
    st, config, dates = setup(store, project)
    prefix = put(store, st, "basket-replay", **config, through=dates[2])
    full = put(store, st, "basket-replay", **config, through=dates[-1], previous=prefix)
    result = json.loads(store.get_revision(full).content)["result"]
    path = store.project_dir(st.project_id) / "simulation" / (result["key"] + ".db")
    before = sha256(path.read_bytes()).hexdigest()
    accrued = audit(store, st, prefix)["corporate_cash"]
    paid = audit(store, st, full)["corporate_cash"]
    assert accrued["paid_usd"] == 0 and accrued["remaining_receivable_usd"] == 29.05
    assert accrued["first_receivable"] == dates[2] and accrued["first_payment"] is None
    assert paid["paid_usd"] == 29.05 and paid["remaining_receivable_usd"] == 0
    assert paid["peak_receivable_usd"] == 29.05 and paid["first_payment"] == dates[3]
    assert [s["paid_usd"] for s in paid["sources"]] == [12.45, 16.6]
    assert sum(s["paid_usd"] for s in paid["sources"]) == pytest.approx(paid["paid_usd"])
    assert len(paid["rows"]) == paid["rows_count"] == 2 and not paid["rows_truncated"]
    assert paid["rows"][0]["receivable_usd"] == 29.05 and paid["rows"][0]["paid_usd"] == 0
    assert paid["rows"][1]["receivable_usd"] == 0 and paid["rows"][1]["paid_usd"] == 29.05
    assert paid["receivables_are_available_cash"] is False
    assert sha256(path.read_bytes()).hexdigest() == before


def test_duplicate_payment_is_reported_once_and_remains_same_cash_result(store, project):
    st, config, dates = setup(store, project)
    once = put(store, st, "basket-replay", **config, through=dates[-1])
    twice = put(store, st, "basket-replay", **dict(config, dividends=config["dividends"] * 2),
                through=dates[-1], compare=once)
    a, b = audit(store, st, once), audit(store, st, twice)
    assert a["corporate_cash"]["scope"] == a["scope"] == "historical_replay"
    assert b["corporate_cash"]["scope"] == b["scope"] == "paper_replay"
    assert {k: v for k, v in a["corporate_cash"].items() if k != "scope"} == {
        k: v for k, v in b["corporate_cash"].items() if k != "scope"}
    assert b["corporate_events"]["dividends"] == 1
    assert b["corporate_events"]["supplied_dividends"] == 2
    assert b["corporate_events"]["coverage"] == "provided_events_only"
    assert b["gaps"] == ["corporate_action_coverage_not_established"]


def test_corporate_audit_rows_are_bounded_but_totals_cover_whole_prefix(store, project):
    st, config, dates = setup(store, project, days=20, events=8)
    ref = put(store, st, "basket-replay", **config, through=dates[-1])
    result = audit(store, st, ref)["corporate_cash"]
    assert result["rows_count"] == 16 and len(result["rows"]) == 6 and result["rows_truncated"]
    assert result["paid_usd"] == pytest.approx(29.05 * 8)
    assert result["remaining_receivable_usd"] == 0
    assert len(result["sources"]) == 2
