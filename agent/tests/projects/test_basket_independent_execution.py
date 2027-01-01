"""Independent rule evaluation and checkpoint restart use distinct real ledgers."""

from hashlib import sha256
import json

import pytest

from src.portfolio.service import PortfolioService
from .test_basket_corporate_audit import setup
from .test_research_panel import put


def test_independent_replay_confirms_partial_admission_and_restart(store, project):
    idea, config, days = setup(store, project, events=0)
    config["participation"] = 0.00005  # 10 of 35 requested shares on the first real matching step.
    baseline = put(store, idea, "basket-replay", **config, through=days[-1])
    prefix = put(store, idea, "basket-replay", **config, through=days[3], compare=baseline)
    continued = put(store, idea, "basket-replay", **config, through=days[-1], compare=baseline, previous=prefix)
    native = json.loads(store.get_revision(continued).content)["result"]
    original = json.loads(store.get_revision(baseline).content)["result"]
    paths = [store.project_dir(idea.project_id) / "simulation" / (x["key"] + ".db") for x in (native, original)]
    before = [sha256(p.read_bytes()).hexdigest() for p in paths]
    def pin(revision):
        return dict(idea=idea.idea_id, revision=revision)
    request = dict(execution=dict(basket=pin(continued), reference=pin(baseline), restart_from=pin(prefix)))
    result = PortfolioService().review(request)["execution"]
    evidence = result["basket_evidence"]
    assert evidence["independent"]["status"] == "matched"
    assert evidence["independent"]["distinct_accounts"] and original["account"] != native["account"]
    assert evidence["independent"]["first"] is None
    assert result["first"]["stage"] == "order" and result["first"]["expected"]["quantity"] == 35
    assert result["first"]["actual"]["quantity"] == 10
    assert result["unknown"] == 0 and not result["conflicts"] and result["recovery"] == ["matched"]
    assert evidence["restart_check"]["status"] == "matched"
    assert evidence["restart_check"]["before"] == evidence["restart_check"]["after"]
    assert evidence["restart_check"]["orders_preserved"] > 0 and not result["resend"]
    assert evidence["first_capacity_gap"]["cap"] == 10
    assert evidence["first_capacity_gap"]["reason"] == "daily_volume_cap_binds"
    assert all(not d["changes"] and not d["gaps"] for d in evidence["decisions"])
    assert [sha256(p.read_bytes()).hexdigest() for p in paths] == before
    with pytest.raises(ValueError, match="independent"):
        PortfolioService().review(dict(execution=dict(basket=pin(baseline), reference=pin(baseline))))
    with pytest.raises(ValueError, match="prefix"):
        PortfolioService().review(dict(execution=dict(basket=pin(continued), reference=pin(baseline),
                                                    restart_from=pin(baseline))))
