"""A strategy's bounded stage evidence is directly readable from each tool surface."""

import json

from src.projects.store import ProjectStore
from src.tools.project_tool import ProjectTool


def test_read_stages_without_exporting_notes(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    with_store = ProjectStore()
    try:
        project = with_store.create_project("Stage read")
        strategy = with_store.create_idea(project.project_id, kind="strategy", title="AAPL models", universe="US")
        tool = ProjectTool(store=with_store)
        result = json.loads(tool.execute(action="research", id=strategy.idea_id, query="stages", run_dir="unused"))
        assert result["status"] == "ok" and result["stages"] == [] and not result["truncated"]
        assert result["missing"] == ["backtest", "holdout", "shadow"]
        assert "documents" not in result
        assert json.loads(tool.execute(action="research", query="stages"))["query"] == "stages"
        plain = with_store.create_idea(project.project_id, kind="hypothesis", title="Revenue")
        assert json.loads(tool.execute(action="research", id=plain.idea_id, query="stages"))["status"] == "error"
    finally:
        with_store.close()
