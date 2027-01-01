"""Risk analysis uses the selected immutable simulated ledger and neutralizes funding."""

import json
import sqlite3
from dataclasses import replace

import pytest

from .test_research_panel import freeze, put, sample, strategy


def saved(store, ref):
    return json.loads(store.get_revision(ref).content)["result"]


@pytest.fixture(name="source")
def _basket_source(store, project):
    st = strategy(store, project)
    records = sample(2, 8)
    for row in records:
        if row["kind"] == "bar":
            value = 100.0 + int(row["security"])
            row.update(open=value, high=value, low=value, close=value)
    panel = freeze(store, st, records)
    dates = sorted({r["day"] for r in records if r["kind"] == "bar"})
    rules = [put(store, st, "panel-rule", panel=panel, text="fixed test scope", weight=w,
                 tests=[dict(metric="member", op="eq", value=1)]) for w in (0.1, 0.2)]
    config = dict(panel=panel, rules=[dict(revision=r, rank_by="close", share=0.5, top_n=1) for r in rules],
                  cash=10000.0, participation=0.05, flows=[
                      dict(id="deposit", day=dates[1], amount_usd=1000.0),
                      dict(id="withdraw", day=dates[3], amount_usd=-1000.0),
                      dict(id="withdraw2", day=dates[5], amount_usd=-1000.0)])
    prefix = put(store, st, "basket-replay", **config, through=dates[3])
    full = put(store, st, "basket-replay", **config, through=dates[-1], previous=prefix)
    return st, rules, prefix, full, dates


def test_saved_basket_risk_restores_only_selected_prefix_and_neutralizes_funding(store, source):
    st, rules, prefix, full, dates = source
    config = dict(basket=prefix, rule=rules[0], losses=1, drawdown=1.0, cooldown=2)
    a = saved(store, put(store, st, "cooldown", **config))
    b = saved(store, put(store, st, "cooldown", **dict(config, basket=full)))
    assert [r["day"] for r in a["rows"]] == dates[:4]
    assert len(b["rows"]) == 8
    assert a["rows"] == b["rows"][:4]
    assert all(r["status"] == "open" and r["nav"] == pytest.approx(5000.0) for r in b["rows"])
    assert saved(store, full)["rows"][-1]["sleeves"][0]["nav"] == 4500.0
    assert b["basis"]["rule"] == rules[0] and b["basis"]["nav_basis"] == "cash_flow_neutral"
    assert b["basis"]["sessions"] == 8


def test_basket_risk_rejects_other_strategy_rule_and_mixed_manual_decisions(store, project, source):
    st, rules, prefix, _, dates = source
    config = dict(basket=prefix, rule=rules[0], losses=1, drawdown=1.0, cooldown=2)
    with pytest.raises(ValueError, match="basket and rule alone"):
        put(store, st, "cooldown", **dict(config, days=[dict(day=dates[0], nav=1.0, current=0.1, target=0.2, valid=True)]))
    with pytest.raises(ValueError, match="choose a rule"):
        put(store, st, "cooldown", **dict(config, rule="note_unknown_r1"))
    other = store.create_idea(project.project_id, kind="strategy", title="Other", source="user",
                              universe="US", instruments=["DEMO.US"])
    with pytest.raises(ValueError, match="invalid basket-replay"):
        put(store, other, "cooldown", **config)


def test_basket_risk_rejects_changed_close_clock_and_linked_database(store, source):
    st, rules, prefix, full, _ = source
    config = dict(basket=full, rule=rules[0], losses=1, drawdown=1.0, cooldown=2)
    data = saved(store, full)
    path = store.project_dir(st.project_id) / "simulation" / (data["key"] + ".db")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE events SET instant=replace(instant,'20:00:00','19:59:59') WHERE kind='basket'")
    with pytest.raises(ValueError, match="exchange close times"):
        put(store, st, "cooldown", **config)
    moved = path.with_suffix(".saved")
    path.rename(moved)
    path.symlink_to(moved)
    with pytest.raises(ValueError, match="original basket ledger"):
        put(store, st, "cooldown", **config)


def test_basket_risk_binding_cannot_move_to_another_sleeve_or_version(store, source, monkeypatch):
    st, rules, _, full, _ = source
    stop = put(store, st, "cooldown", basket=full, rule=rules[0], losses=2, drawdown=1.0, cooldown=2)
    config = json.loads(store.get_revision(full).content)["input"]
    config.pop("previous")
    config["rules"][0]["pause"] = stop
    selected = saved(store, put(store, st, "basket-replay", **config))
    assert selected["count"] == 8
    config["rules"][0]["pause"] = ""
    config["rules"][1]["pause"] = stop
    with pytest.raises(ValueError, match="this rule and frozen basket version"):
        put(store, st, "basket-replay", **config)
    config["rules"][0]["pause"] = stop
    config["rules"][1]["pause"] = ""
    original = store.get_revision
    revision = original(stop)
    document = json.loads(revision.content)
    document["result"]["basis"]["version"] = "0" * 64
    monkeypatch.setattr(store, "get_revision", lambda ref: replace(revision, content=json.dumps(document))
                        if ref == stop else original(ref))
    with pytest.raises(ValueError, match="this rule and frozen basket version"):
        put(store, st, "basket-replay", **config)


def test_read_only_basket_audit_covers_full_prefix_and_keeps_money_and_cost_boundaries(store, source):
    from hashlib import sha256
    from src.projects.basket import audit

    st, _, prefix, full, _ = source
    doc = saved(store, full)
    path = store.project_dir(st.project_id) / "simulation" / (doc["key"] + ".db")
    before = sha256(path.read_bytes()).hexdigest()
    short, long = audit(store, st, prefix), audit(store, st, full)
    assert short["sessions"] == 4 and long["sessions"] == 8
    assert long["net_flow_usd"] == -1000 and long["fees_usd"] == 0
    assert long["cash"] == long["inventory"] == long["allocation"] == "matched"
    assert long["fee_basis"] == "original_engine_schedule_not_broker_receipts"
    assert long["corporate_events"]["coverage"] == "provided_events_only"
    assert long["scope"] == "historical_replay"
    assert sha256(path.read_bytes()).hexdigest() == before


def test_audit_from_read_tool_selects_saved_prefix(store, source):
    from src.tools.project_tool import ProjectTool

    idea, _, prefix, full, dates = source
    read = ProjectTool(store=store)
    for ref, n in ((prefix, 4), (full, len(dates))):
        result = json.loads(read.execute(action="research", id=idea.idea_id, query=f"audit:{ref}"))
        assert result["audit"]["sessions"] == n
        assert result["audit"]["through"] == dates[n - 1]
