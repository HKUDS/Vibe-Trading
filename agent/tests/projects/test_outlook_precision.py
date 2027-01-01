"""A source date remains a date rather than a fabricated midnight instant."""

from copy import deepcopy
from datetime import datetime, UTC

import pytest

from src.projects.thesis_case import write
from src.projects.reaction import events
from .test_review_research import sample


def test_guidance_keeps_unknown_publication_as_observed_only(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Calls", instruments=["DEMO"], source="user")
    cfg = sample("guidance")
    with pytest.raises(ValueError, match="one object.*not a list"):
        write(store, idea, dict(schema="call-guidance/v1", input=[cfg["input"]]), "user")
    cfg["input"]["passages"] = [cfg["input"]["passages"][0]]
    p = cfg["input"]["passages"][0]
    p.update(occurred="2025-04-15", published=None)
    saved = write(store, idea, cfg, "user")
    doc = saved["document"]
    assert doc["input"]["passages"][0]["occurred"] is None
    assert doc["input"]["passages"][0]["occurred_date"] == "2025-04-15"
    assert doc["input"]["passages"][0]["published"] is None
    assert doc["result"]["latest"] == [4, 5]
    assert not doc["result"]["historical_ready"] and doc["result"]["clock"] == "received"
    assert doc["result"]["rows"][0]["time_issue"] == ["unknown_occurrence_time", "unknown_publication_time"]
    published = list(events(store, idea, [saved["revision"]], "DEMO", "published", datetime.now(UTC)))
    received = list(events(store, idea, [saved["revision"]], "DEMO", "received", datetime.now(UTC)))
    assert published[0]["reason"] == "unknown_precision" and received[0]["reason"] is None
    dated = deepcopy(cfg)
    dated["input"]["passages"][0].update(published="2025-04-16", published_date=None)
    dated = write(store, idea, dated, "user")["document"]
    assert dated["input"]["passages"][0]["published"] is None
    assert dated["input"]["passages"][0]["published_date"] == "2025-04-16"
    invalid = deepcopy(cfg)
    invalid["input"]["passages"][0].update(published="2099-04-16")
    with pytest.raises(ValueError, match="source date"):
        write(store, idea, invalid, "user")


def test_transcript_date_precision_survives_restart_and_retries(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Replay", instruments=["DEMO"], source="user")
    p = sample("guidance")["input"]["passages"][0]
    p.update(occurred="2025-04-15", published=None, status="final")
    source = dict(instrument="DEMO", event=p["event"], as_of="2026-01-31T23:00:00Z", passages=[p])
    cfg = dict(schema="call-stream/v1", input=source)
    first = write(store, idea, cfg, "user")
    followup = deepcopy(first["document"]["input"])
    followup["previous"] = first["revision"]
    result = write(store, idea, dict(schema="call-stream/v1", input=followup), "user")["document"]["result"]
    assert result["added"] == 0 and result["alerts"] == []
    assert result["history"][0]["published"] is None
    assert "unknown_publication_time" in result["history"][0]["time_issue"]
    assert all("T00:00:00" not in str(v) for v in result["history"][0].values())


def test_visible_guidance_uses_one_clock_for_the_entire_batch(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="One timeline", instruments=["DEMO"], source="user")
    cfg = sample("guidance")
    known = deepcopy(cfg["input"]["passages"][0])
    known.update(event="known", retrieved="2025-08-01T12:00:00Z")
    unknown = dict(known, event="unknown", occurred="2025-06-15T12:00:00Z", published=None,
                   retrieved="2025-07-01T12:00:00Z", excerpt="EPS 3 to 4.", quote="EPS 3 to 4.",low=3,high=4)
    cfg["input"]["passages"] = [known, unknown]
    r = write(store, idea, deepcopy(cfg), "user")["document"]["result"]
    assert r["clock"] == "received" and r["latest"] == [4, 5]
    assert [p["event"] for p in r["rows"]] == ["unknown", "known"]
    assert r["rows"][-1]["change"] == [1, 1]
    cfg["input"]["passages"] = [known, dict(unknown, retrieved="2026-02-01T12:00:00Z")]
    r = write(store, idea, cfg, "user")["document"]["result"]
    assert r["clock"] == "published" and r["historical_ready"]
    assert [p["event"] for p in r["rows"]] == ["known"]


def test_guidance_compares_only_compatible_actual_units(store, project):
    from .test_financial_facts import example_document, example_fact

    idea = store.create_idea(project.project_id, kind="hypothesis", title="Guidance", instruments=["DEMO"], source="user")
    facts = example_document(example_fact(value=4500000000, unit="USD"))
    facts["subject"] = "DEMO"
    facts["sources"][0].update(available_at="2026-01-05T10:00Z", retrieved_at="2026-01-05T10:21Z", method="filing")
    saved = write(store, idea, dict(schema="financial-facts/v1", input=facts, as_of="2026-01-06T00:00Z"), "user")
    cfg = sample("guidance")
    args = cfg["input"]
    args.update(passages=args["passages"][:1], facts=[saved["revision"]], metric="revenue",
                definition=facts["facts"][0]["definition"], unit="USD billion")
    result = write(store, idea, cfg, "user")["document"]["result"]
    assert result["actual"] == 4.5 and result["actual_raw"] == 4500000000 and result["inside"]
    assert result["latest"] == [4, 5]
    for key, value in [("unit", "EUR billion"), ("currency", "EUR"), ("scope", "cloud"), ("definition", "adjusted")]:
        changed = deepcopy(cfg)
        changed["input"][key] = value
        unpaired = write(store, idea, changed, "user")["document"]["result"]
        assert unpaired["actual_issue"] and unpaired["actual"] is None and unpaired["inside"] is None
