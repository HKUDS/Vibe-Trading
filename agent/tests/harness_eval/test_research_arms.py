"""Scorer controls only. These synthetic answers are not model runs."""

import json

import pytest
from evals.harness.research_arms import ARMS, CASES, evaluate, fingerprint


def test_identical_inputs_and_abstentions(tmp_path):
    assert len(evaluate(tmp_path)["not_evaluable"]) == len(CASES)
    for key, (_, expected) in CASES.items():
        for arm, roles in ARMS.items():
            path = tmp_path / key / arm
            path.mkdir(parents=True)
            (path / "receipt.json").write_text(
                json.dumps(dict(task_sha256=fingerprint(key), roles=roles, model="test", usd=0.1, seconds=30))
            )
            (path / "answer.json").write_text(
                json.dumps(dict(answer=dict(team=expected, single=None, without_reviewer="wrong")[arm]))
            )
    report = evaluate(tmp_path)["summary"]
    assert report["team"]["error_rate"] == 0 and report["team"]["coverage"] == 1
    assert report["single"]["error_rate"] is None and report["single"]["coverage"] == 0
    assert report["without_reviewer"]["errors"] == len(CASES)
    (tmp_path / "05/team/receipt.json").write_text("{}")
    assert evaluate(tmp_path)["not_evaluable"] == {"05": ["team"]}
    for arm in ARMS:
        receipt = tmp_path / "34" / arm / "receipt.json"
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), model="different")))
    with pytest.raises(ValueError, match="mix models"):
        evaluate(tmp_path)


def test_import_recording_envelope():
    from evals.harness.research_arms import evaluate_recordings

    catalog = evaluate_recordings({})
    assert len(catalog["tasks"]) == len(CASES)
    assert all("expected" not in t for t in catalog["tasks"])
    recordings = {
        "34": {
            arm: dict(
                receipt=dict(roles=roles, model="control", task_sha256=fingerprint("34"), seconds=10, usd=0.1),
                answer=dict(answer=CASES["34"][1]),
            )
            for arm, roles in ARMS.items()
        }
    }
    assert evaluate_recordings(recordings)["summary"]["team"]["correct"] == 1
    recordings["34"]["single"]["receipt"]["usd"] = 2
    assert "34" in evaluate_recordings(recordings)["not_evaluable"]
