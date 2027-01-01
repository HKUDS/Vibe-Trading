"""New comparisons retain the actual decision rule without rewriting old research."""

from hashlib import sha256
from pathlib import Path

import pytest

from src.projects.model_pair import Comparison, _execution_evidence
from src.projects.thesis_case import _ref
from src.projects.trained import digest

from .test_review_research import sample, save


def test_new_pair_pins_rule_and_execution_sources(store, project):
    strategy = store.create_idea(project.project_id, kind="strategy", title="Local models", universe="US",
                                 source="user", instruments=["DEMO.US"])
    refs = [save(store, strategy, name)["revision"] for name in ("model-a", "model-b")]
    record = save(store, strategy, "pair", models=refs)
    result = record["document"]["result"]
    rule = result["decision_rule"]
    assert rule["condition"] == "score > 0"
    assert rule["positive_target"] == record["document"]["input"]["max_weight"]
    assert rule["execution_price"] == "same_session_open"
    assert rule["valuation_price"] == "same_session_close"
    assert rule["lot_size"] == 1 and rule["volume_fraction"] == 0.01
    for arm in result["rows"]:
        for row in arm["rows"]:
            if row["state"] == "decision":
                assert row["target"] == (rule["positive_target"] if row["score"] > 0 else rule["otherwise_target"])
    root = Path(__file__).resolve().parents[2]
    sources = result["implementation"]["files"]
    assert sources["src/projects/model_pair.py"] == sha256((root / "src/projects/model_pair.py").read_bytes()).hexdigest()
    assert result["implementation"]["sha256"] == digest(sources)
    import json

    reread = _ref(store, strategy, record["revision"], "model-pair/v1")
    assert json.loads(reread.content)["result"]["decision_rule"] == rule


def test_execution_evidence_changes_when_terms_change():
    terms = sample("pair")["input"]
    terms["models"] = ["first", "second"]
    original = _execution_evidence(Comparison.model_validate(terms))
    changed = _execution_evidence(Comparison.model_validate(dict(terms, max_weight=.35, fee_per_unit=.02)))
    assert original["implementation"] == changed["implementation"]
    assert original["decision_rule"]["positive_target"] != changed["decision_rule"]["positive_target"]
    assert changed["decision_rule"]["fees"]["additional_per_unit"] == pytest.approx(.02)
