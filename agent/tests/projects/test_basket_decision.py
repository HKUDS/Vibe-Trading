"""A real basket checkpoint drives independent decision scenarios and source checks."""

import hashlib
import json

import pytest

from src.projects.decisions import explain
from src.projects.basket_decision import _book_values
from .test_basket_risk_source import _basket_source as _basket_source


def test_basket_decision_uses_same_funded_state_and_preserves_original_ledger(store, source):
    st, rules, _, full, dates = source
    document = json.loads(store.get_revision(full).content)
    path = store.project_dir(st.project_id) / "simulation" / (document["result"]["key"] + ".db")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    request = dict(basket=full, target=0.05, source="Explicit retrospective test, not historical human trading")
    result = explain(store, st, request)
    from src.tools.research_fields import revision_summary

    ledger = revision_summary(dict(schema="basket-replay/v1", revision=full, idea_id=st.idea_id, document=document))
    assert ledger["ledger_check"] == dict(action="research", id=st.idea_id, query="audit:" + full)
    receipt = revision_summary(dict(schema="decision-review/v1", revision="decision", idea_id=st.idea_id,
                                    document=dict(input=request, result=result)))
    assert receipt["full_read"]["query"] == "full:decision"
    short = receipt["document"]["result"]
    assert short["rows"] == result["rows"] and short["control"] == result["control"]
    assert all(p["last"] == path["rows"][-1] for p, path in zip(short["paths"], result["paths"]))
    assert all(p["first_after_decision"] == path["rows"][1] for p, path in zip(short["paths"], result["paths"]))
    assert result["scope"] == "counterfactual_replay" and result["status"] == "simulated"
    assert result["day"] == dates[0] and result["first"]["stage"] == "target"
    assert result["original"] == pytest.approx(0.15) and result["target"] == 0.05
    assert result["control"]["status"] == "matched" and result["control"]["count"] == 8
    assert result["rule"] == rules and result["version"] == document["result"]["version"]
    assert len({p["account"] for p in result["paths"]}) == 3
    assert document["result"]["account"] not in {p["account"] for p in result["paths"]}
    paths = {p["plan"]: p["rows"] for p in result["paths"]}
    assert all(not p[0]["holdings"] and p[0]["cash"] == 10000 for p in paths.values())
    assert all(not p["holdings"] for p in paths["hold"])
    assert paths["manual"][-1]["holdings"][result["symbol"]] < paths["original"][-1]["holdings"][result["symbol"]]
    assert all(row["net"] == 0 for row in result["rows"]), "external flows must not become profit"
    assert sum(result["attribution"][k] for k in ("sizing", "timing", "execution", "fee", "residual")) == result["attribution"]["net"]
    assert explain(store, st, request) == result
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_basket_decision_rejects_mixed_evidence_wrong_cutoff_and_unknown_stock(store, source):
    st, _, _, full, dates = source
    request = dict(basket=full, target=0.05, source="Retrospective test")
    for extra, message in [
        (dict(review="another-review"), "omit other execution"),
        (dict(outcome="imported"), "omit other execution"),
        (dict(through=dates[-2]), "frozen window"),
        (dict(symbol="UNOBSERVED.US"), "observed recommendation"),
        (dict(source=""), "hypothesis"),
    ]:
        with pytest.raises(ValueError, match=message):
            explain(store, st, dict(request, **extra))
    other = store.create_idea(st.project_id, kind="strategy", title="Other strategy", source="user", universe="US")
    with pytest.raises(ValueError, match="invalid basket-replay"):
        explain(store, other, request)


def test_control_precision_matches_money_but_never_hides_price_or_share_differences():
    a = dict(nav=100128.98999999999, cash=2.0, holdings={"AAPL.US": 1}, price=2.000001)
    assert _book_values(a) == _book_values(dict(a, nav=100128.99))
    assert _book_values(a) != _book_values(dict(a, nav=100129.0))
    assert _book_values(a) != _book_values(dict(a, price=2.000002))
    assert _book_values(a) != _book_values(dict(a, holdings={"AAPL.US": 2}))


def test_latest_decision_waits_for_a_later_session_and_over_budget_is_rejected(store, source):
    st, _, _, full, dates = source
    pending = explain(store, st, dict(basket=full, day=dates[-1], target=0.05, source="Posthoc scenario"))
    assert pending["status"] == "pending" and pending["attribution"] is None
    assert pending["feasible"] is None and "price_window_pending" in pending["gaps"]
    assert len({r["nav"] for r in pending["rows"]}) == 1
    with pytest.raises(ValueError, match="funded sleeve budget"):
        explain(store, st, dict(basket=full, target=1.0, source="Posthoc scenario"))
