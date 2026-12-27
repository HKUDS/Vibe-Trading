"""Recovery guidance keeps reference provenance checks and unknown release time."""

import pytest

from src.projects.thesis_case import write
from .test_review_research import sample


def test_reference_recovery_does_not_accept_a_description_as_a_revision(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Consensus", instruments=["DEMO"], source="user")
    cfg = sample("consensus")
    cfg["input"].update(facts=["period=+1y"])
    with pytest.raises(ValueError, match="use facts=\\[\\]"):
        write(store, idea, cfg, "user")
    cfg["input"].update(facts=[], forecast="sell-side consensus")
    with pytest.raises(ValueError, match="omit it or use null"):
        write(store, idea, cfg, "user")
    cfg["input"].update(forecast=None, review_ref="no prior review")
    with pytest.raises(ValueError, match="existing thesis-review"):
        write(store, idea, cfg, "user")
    assert not store.list_notes(project.project_id)
    cfg["input"].update(review_ref=None, rows=[dict(vintage="current", value=20.0, retrieved=cfg["input"]["as_of"], published=None)])
    saved = write(store, idea, cfg, "user")
    result = saved["document"]["result"]
    assert result["selected"] is None
    assert result["rows"][-1]["gaps"][0]["reason"] == "unknown_release"
