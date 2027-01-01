"""A newly frozen research exit cannot be attached retroactively to old fills."""

from hashlib import sha256
import json
import sqlite3

import pytest

from src.portfolio.service import PortfolioService
from .test_research_panel import strategy, sample, freeze, put


def test_predeclared_local_exit_reuses_native_fees_and_keeps_old_time_guard(store, project):
    idea = strategy(store, project)
    records = sample(1, 8)
    days = sorted(r["day"] for r in records if r["kind"] == "bar")
    for r in records:
        if r["kind"] == "bar":
            value = 100.0 + days.index(r["day"])
            r.update(open=value, high=value + 1, low=value - 1, close=value)
    panel = freeze(store, idea, records)
    rule = put(store, idea, "panel-rule", panel=panel, text="declared historical membership",
               weight=0.5, tests=[dict(metric="member", op="eq", value=1)])
    terms = dict(schema="basket-exit-plan/v1", panel=panel, rules=[rule], symbol="DEMO.US",
                 entry_day=days[1], quantity=8, sessions=3, phase="open", fee_schedule="legacy_v1",
                 source="User research hypothesis, before this local replay only")
    note, _ = store.save_note(project_id=project.project_id, idea_id=idea.idea_id,
                              subject="Freeze before replay", content=json.dumps(terms),
                              data_as_of=days[-1], source="user")
    config = dict(panel=panel, rules=[dict(revision=rule, share=1.0, top_n=1, rank_by="close")],
                  cash=10000.0, participation=1.0, exit_plan=note.revision_id, exit_on=days[3])
    revision = put(store, idea, "basket-replay", **config, through=days[-1])
    result = json.loads(store.get_revision(revision).content)["result"]
    proof = result["exit_plan"]
    assert proof["planned_exit_day"] == days[4] and proof["actual_exit_on"] == days[3]
    assert proof["frozen_at"] < proof["engine_started_at"] and proof["historical_availability"] == "not_asserted"
    path = store.project_dir(idea.project_id) / "simulation" / (result["key"] + ".db")
    before = sha256(path.read_bytes()).hexdigest()
    pin = dict(idea=idea.idea_id, revision=revision)
    request = dict(journal=dict(basket=pin, symbol="DEMO.US", currency="USD", source="project_basket"))
    reviewed = PortfolioService().review(request)["journal"]
    row = reviewed["rows"][0]
    assert row["quantity"] == 8 and row["reason"] is None and row["exit_day"] == days[4]
    assert row["net"] == pytest.approx(14.02) and row["same_cost_net"] == pytest.approx(14.02)
    assert row["rule_net"] == pytest.approx(22.02)
    assert row["exit_effect"] == -8.0
    assert reviewed["rule"]["basis"] == "before_local_research_replay_not_historical_availability"
    assert reviewed["cost_reconciliation"]["supplied_fees"] == 1.98 and not reviewed["open_lots"]
    assert reviewed["basket_evidence"]["opening_cash_usd"] == 10000.0
    assert reviewed["basket_evidence"]["closing_cash_usd"] == 10014.02
    assert reviewed["basket_evidence"]["closing_nav_usd"] == 10014.02
    assert sha256(path.read_bytes()).hexdigest() == before
    original_config = {k: v for k, v in config.items() if k != "exit_on"}
    control = put(store, idea, "basket-replay", **original_config, through=days[-1])
    original = PortfolioService().review(dict(journal=dict(
        request["journal"], basket=dict(idea=idea.idea_id, revision=control))))["journal"]
    assert original["rows"][0]["net"] == pytest.approx(row["rule_net"])
    assert original["basket_evidence"]["closing_nav_usd"] == 10022.02
    assert original["basket_evidence"]["account"] != reviewed["basket_evidence"]["account"]
    assert original["rule"]["revision"] == reviewed["rule"]["revision"] == note.revision_id
    with pytest.raises(ValueError, match="replacement"):
        PortfolioService().review(dict(journal=dict(request["journal"], rule=dict(
            defined_at=note.created_at, sessions=3, source="later manual rule", fee_bps=0.0))))
    with sqlite3.connect(path) as db:
        body = dict(proof, engine_started_at="2000-01-01T00:00:00+00:00")
        db.execute("UPDATE events SET detail=? WHERE kind='basket_plan'", (json.dumps(body),))
    with pytest.raises(ValueError, match="not frozen before"):
        PortfolioService().review(request)
