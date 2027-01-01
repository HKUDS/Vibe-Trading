"""A collected draft can be preserved while its publisher clock stays unknown."""
from copy import deepcopy

import pytest

from src.projects import Project, ProjectStore
from src.projects.thesis_case import write
from .test_review_research import sample


def test_date_only_news_keeps_receipt_and_cannot_backfill_public_view(store, project):
    idea=store.create_idea(project.project_id,kind="hypothesis",title="News",instruments=["DEMO"],source="user")
    cfg=sample("news")
    d=cfg["input"]
    v=deepcopy(d["editions"][0])
    v.update(version="current-page",published="2026-09-04",received="2026-09-04T15:00:00Z",status="observed")
    d.update(editions=[v],cutoffs=["2026-09-04T14:00:00Z","2026-09-04T16:00:00Z"])
    saved=write(store,idea,deepcopy(cfg),"user")
    result=saved["document"]["result"]
    assert result["status"] == "incomplete"
    assert result["editions"][0]["published"] is None
    assert result["editions"][0]["published_date"] == "2026-09-04"
    assert result["rows"][0]["observed"] is None
    assert result["rows"][1]["observed"]["version"] == "current-page"
    assert all(r["reconstruction"] is None for r in result["rows"])
    assert result["gaps"][0]["reason"] == "unknown_publication_time"
    again=deepcopy(cfg)
    again["input"]["editions"][0]["received"]="2026-09-04T16:00:00Z"
    repeated=write(store,idea,again,"user")
    assert repeated["revision"] == saved["revision"] and not repeated["created"]
    changed=deepcopy(cfg)
    changed["input"]["editions"][0]["excerpt"] += "Changed text"
    with pytest.raises(ValueError,match="conflicting edit"):
        write(store,idea,changed,"user")


def test_news_replay_compares_publication_instants(
    store: ProjectStore, project: Project
) -> None:
    idea = store.create_idea(
        project.project_id,
        kind="hypothesis",
        title="News",
        instruments=["DEMO"],
        source="user",
    )
    cfg = sample("news")
    saved = write(store, idea, deepcopy(cfg), "user")

    # The second edition was published at 11:00 UTC and first received at 11:05.
    update = cfg["input"]["editions"][1]
    update.update(
        published="2026-01-06T06:00:00-05:00", received="2026-01-06T11:10:00Z"
    )
    repeated = write(store, idea, deepcopy(cfg), "user")
    assert not repeated["created"]
    assert repeated["revision"] == saved["revision"]
    assert repeated["document"] == saved["document"]

    for change in (
        {"published": "2026-01-06T06:00:01-05:00"},
        {"published": "2026-01-06"},
        {"received": "2026-01-06T11:04:59Z"},
        {"excerpt": "Changed text"},
    ):
        changed = deepcopy(cfg)
        changed["input"]["editions"][1].update(change)
        with pytest.raises(ValueError, match="conflicting edit"):
            write(store, idea, changed, "user")
