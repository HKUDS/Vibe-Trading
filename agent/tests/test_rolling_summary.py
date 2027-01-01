"""A bounded rolling reply retains failures, expiry, source and label chronology."""

from copy import deepcopy
import json

from src.tools.research_fields import revision_summary


def test_long_rolling_preview_keeps_every_training_outcome():
    samples = [dict(at=f"2025-03-{i:02d}T20:00:00Z", label_at=f"2025-04-{i:02d}T20:00:00Z",
                    values=[123.45, 12345678.], label=.0123456789012345) for i in range(1, 30)]
    rule = dict(revision="note_original_r1", samples=samples, points=[dict(at="2025-04-01T13:30:00Z",
                values=[123.45, 12345678.], nav=100000, current=0)],
                data_sources=["original and appended receipt with known label units"])
    runs = [dict(through="2025-03-31T20:00:00Z", status="failed", reason="missing_training_data"),
            dict(through="2025-04-30T20:00:00Z", status="trained", version="a"*64, model=dict(params="x"*5000)),
            dict(through="2025-05-30T20:00:00Z", status="late", version="b"*64)]
    row = dict(schema="rolling-model/v1", revision="note_preview_r1", idea_id="idea_1",
               document=dict(input=dict(action="preview", rule=rule), result=dict(rule=rule, runs=runs,
                   rows=[dict(status="expired", version=None, allowed=0, at="2025-04-01T13:30:00Z")],
                   status="preview", scope="historical_replay", tickets={})))
    original = deepcopy(row)
    compact = revision_summary(row)
    assert row == original
    assert len(json.dumps(compact)) < 6800
    result = compact["document"]["result"]
    assert [r["status"] for r in result["runs"]] == ["failed", "trained", "late"]
    assert result["runs"][0]["reason"] == "missing_training_data"
    assert result["rows"][0]["version"] is None
    assert result["rule"]["samples_count"] == len(samples)
    assert result["rule"]["samples_last"]["label_at"] == samples[-1]["label_at"]
    assert result["rule"]["data_sources"] == rule["data_sources"]
    assert compact["full_read"]["query"] == "full:note_preview_r1"
    assert "input/rule/samples" in compact["rolling_read"]


def test_first_drift_and_expiry_are_not_hidden_by_the_first_normal_day():
    rows = [dict(at=f"2025-04-{i:02d}T13:30:00Z", status="paper", drift=False,
                 version="a"*64, allowed=1, contributions="x"*300) for i in range(1,30)]
    rows[7].update(status="drift", drift=True, allowed=0)
    rows[15].update(status="expired", version=None, allowed=0)
    row = dict(schema="rolling-model/v1", revision="preview", idea_id="idea",
               document=dict(input=dict(rule={}), result=dict(rule={}, runs=[], rows=rows)))
    result = revision_summary(row)["document"]["result"]
    assert [r["index"] for r in result["rows"]] == [0,7,15,28]
    assert result["rows"][2]["version"] is None
    assert len(result["decision_times"]) == len(rows)
    assert all("contributions" not in r for r in result["rows"])
