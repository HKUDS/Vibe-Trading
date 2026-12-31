"""Compact decision evidence preserves exact saved rows and a precise read path."""

from copy import deepcopy
from datetime import date, timedelta
import json

from src.tools.research_fields import revision_summary


def _comparison(count=100):
    days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(count)]
    arms = []
    for arm in range(2):
        rows = []
        for i, day in enumerate(days):
            rows.append(dict(
                day=day, score=i / 100 + arm, target=0.25 if i >= 2 else 0,
                quantity=5 if i == 2 else 0, shares=5 if i >= 2 else 0,
                price=100 if i == 2 else None, fee=1 if i == 2 else 0,
                cash=9500 if i >= 2 else 10000, nav=10000,
                state="volume_limit" if i == 4 else "decision",
                explanation={"contributions": [{"feature": "volume", "input": 12345, "version": "a" * 64}]},
            ))
        if arm and len(rows) > 3:
            rows[3].update(target=0, quantity=-5, shares=0)
        arms.append(dict(revision=f"model{arm}", version=str(arm) * 64, rows=rows, fees=1, eligible=True))
    return dict(schema="model-pair/v1", revision="note_pair_r1", idea_id="idea_one", document=dict(
        input={"days": [dict(day=d, values=[100, 12345]) for d in days], "fee_per_unit": .005},
        result=dict(rows=arms, status="historical_paper", forward_return=None),
    ))


def test_saved_decision_anchors_are_bounded_and_exact():
    original = _comparison()
    frozen = deepcopy(original)
    result = revision_summary(original)
    assert original == frozen
    assert len(json.dumps(result)) < 6800
    body = result["document"]["result"]
    assert body["first_action_difference"] == {
        "day": "2025-01-04", "fields": ["target", "quantity", "shares"],
    }
    for arm_index, arm in enumerate(body["rows"]):
        assert arm["arm_index"] == arm_index and arm["rows_count"] == 100
        assert len(arm["anchors"]) == 5
        assert "rows" not in arm and "rows_first" not in arm
        for anchor in arm["anchors"]:
            row = frozen["document"]["result"]["rows"][arm_index]["rows"][anchor["index"]]
            assert anchor["values"] == [row.get(k) for k in body["decision_columns"]]
        assert arm["decision_days"][3] == "2025-01-04"
    assert result["repeat"]["input"] == {"replay": "note_pair_r1"}
    assert result["full_read"]["query"] == "full:note_pair_r1"
    assert "/documents/0/document/result/rows/{arm_index}/rows/{index}" in result["decision_read"]


def test_summary_does_not_turn_unknown_execution_into_zero():
    record = _comparison()
    last = record["document"]["result"]["rows"][0]["rows"][-1]
    last.pop("quantity")
    last["target"] = None
    result = revision_summary(record)["document"]["result"]
    latest = result["rows"][0]["anchors"][-1]
    assert latest["values"][result["decision_columns"].index("quantity")] is None
    assert latest["values"][result["decision_columns"].index("target")] is None


def test_saved_common_information_digest_is_separate_from_execution_cost():
    first = _comparison(21)
    first["document"]["input"].update(features=["close", "volume"], source="licensed historical receipt")
    changed = deepcopy(first)
    changed["document"]["input"]["fee_per_unit"] = .01
    a = revision_summary(first)["saved_common_input"]
    b = revision_summary(changed)["saved_common_input"]
    assert a["sha256"] == b["sha256"]
    assert a["separate_execution_terms"]["fee_per_unit"] != b["separate_execution_terms"]["fee_per_unit"]
    assert a["features"] == ["close", "volume"] and a["days"] == 21
    assert "not an execution attestation" in a["basis"]
    changed["document"]["input"]["days"][3]["values"][0] += 1
    assert revision_summary(changed)["saved_common_input"]["sha256"] != a["sha256"]
    assert len(json.dumps(revision_summary(first))) < 6800


def test_precise_day_pointer_matches_the_original_file(tmp_path, monkeypatch):
    from src.config.accessor import get_env_config
    from src.tools.read_file_tool import ReadFileTool
    from src.tools.path_utils import FileRoots

    record = _comparison(21)
    summary = revision_summary(record)
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    path = tmp_path / "full.json"
    path.write_text(json.dumps({"documents": [record]}))
    arm = summary["document"]["result"]["rows"][1]
    index = arm["decision_days"].index("2025-01-04")
    response = json.loads(ReadFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        run_dir=str(tmp_path), path=str(path),
        pointer=f"/documents/0/document/result/rows/{arm['arm_index']}/rows/{index}"))
    assert response["status"] == "ok", response
    assert json.loads(response["content"]) == record["document"]["result"]["rows"][1]["rows"][3]


def test_small_records_keep_the_original_shape():
    small = _comparison(2)
    assert revision_summary(small) is small
