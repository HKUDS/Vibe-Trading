"""Saved Classic failures and new Desk launch errors remain visible to callers."""

from __future__ import annotations

import json
from pathlib import Path

import mcp_server
from src.swarm.models import RunStatus, TaskStatus, SwarmAgentSpec, SwarmRun, SwarmTask
from src.swarm.store import SwarmStore
from src.tools.swarm_tool import RunDeskTool


def _run(tmp_path: Path) -> SwarmRun:
    store = SwarmStore(base_dir=tmp_path)
    agent = SwarmAgentSpec(id="analyst", role="Analyst", system_prompt="x", max_retries=0)
    task = SwarmTask(id="t1", agent_id="analyst", prompt_template="do x")
    run = SwarmRun(
        id="r",
        preset_name="demo",
        created_at="2026-01-01T00:00:00Z",
        agents=[agent],
        tasks=[task],
    )
    run.status = RunStatus.failed
    task.status = TaskStatus.failed
    task.error = "LLM call failed with HTTP 401"
    store.create_run(run)
    reloaded = store.load_run(run.id)
    assert reloaded is not None
    return reloaded


def test_get_run_result_surfaces_error(tmp_path):
    """get_run_result / get_swarm_status (_run_to_dict) must expose the error."""
    run = _run(tmp_path)
    view = mcp_server._run_to_dict(run)
    assert view.get("error") and "401" in view["error"]
    assert "401" in (view["tasks"][0].get("error") or "")


def test_in_process_tool_surfaces_launch_error(monkeypatch):
    """A failure before the lead starts reaches the caller with its cause."""
    def refuse(*args, **kwargs):
        raise ValueError("Desk budget configuration is invalid")

    monkeypatch.setattr("src.desk.lead.start_desk_run", refuse)
    view = json.loads(RunDeskTool().execute(
        prompt="Review NVDA.US with the investment committee",
        variables={"target": "NVDA.US", "market": "US"},
    ))
    assert view == {"status": "error", "error": "Desk budget configuration is invalid"}
