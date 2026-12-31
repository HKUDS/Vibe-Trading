"""Quoted RMB unit scales reconcile without changing source values."""

from datetime import datetime, UTC

from src.projects.thesis_case import write
from src.projects.thesis_review import _rows
from .test_thesis_case import filing


def test_source_yuan_thousand_and_ten_thousand_remain_comparable(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Original units", instruments=["DEMO"], source="user")
    refs=[]
    for unit, value in (("元", 50744500000), ("千元", 50744500), ("万元", 5074450)):
        cfg=filing(revenue=value,currency="CNY",scale=unit)
        saved=write(store,idea,cfg,"user")
        row=next(iter(_rows([store.get_revision(saved["revision"])],"DEMO",datetime.now(UTC)).values()))
        assert row["normalized"] == 50744500000 and row["issue"] is None
        assert row["unit"] == unit and row["value"] == value and row["currency"] == "CNY"
        refs.append(saved["revision"])
    # Adding a readable source scale neither merges nor rewrites raw disclosures.
    assert len(set(refs)) == 3
