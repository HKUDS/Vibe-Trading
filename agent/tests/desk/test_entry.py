"""Offline Desk execution through the compatibility entry points."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mcp_server
import pytest
from fastapi.testclient import TestClient

import api_server
import cli.commands.swarm as cli_swarm
import src.api.swarm_routes as swarm_routes
import src.tools.swarm_tool as swarm_tool
from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.swarm import store as store_module
from src.swarm.models import RunStatus, SwarmRun, SwarmTask, TaskStatus
from src.swarm.runtime import SwarmRuntime
from src.swarm.task_store import TaskStore



EQUITY_VARIABLES = {"market": "DEMO-MARKET", "goal": "Find candidates"}
COMMITTEE_VARIABLES = {"market": "DEMO-MARKET", "target": "DEMO"}
EQUITY = "equity_research_team"
COMMITTEE = "investment_committee"


@pytest.fixture(autouse=True)
def offline_startup(isolated, monkeypatch):
    """Keep API lifespan callers offline while retaining real Desk migration."""
    monkeypatch.setattr("src.config.migrate.migrate_legacy_state", lambda: None)
    monkeypatch.setattr("src.preflight.run_preflight", lambda console: None)
    monkeypatch.setattr(api_server, "_start_scheduled_research_executor", lambda: None)
    monkeypatch.setattr(api_server, "_stop_scheduled_research_on_shutdown", AsyncMock())
    monkeypatch.setenv("VIBE_TRADING_CHANNELS_AUTO_START", "false")
    monkeypatch.setattr("src.config.accessor._instance", None)


@pytest.fixture
def registry():
    return SimpleNamespace(policy=ToolPolicy.from_config(get_env_config()))


def _wait_for_terminal(store, run_id):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        run = store.load_run(run_id)
        if run is not None and run.status in (RunStatus.completed, RunStatus.failed, RunStatus.cancelled):
            return run
        sleep(0.01)
    pytest.fail(f"Desk run {run_id} did not reach a terminal state")


def test_agent_alias_and_canonical_tool_launch_the_same_playbook(monkeypatch, registry):
    starts = []

    def start(playbook, *, as_of, budget, origin_session, identity_snapshot):
        assert identity_snapshot is None
        starts.append((playbook, origin_session))
        return "lead-run"

    monkeypatch.setattr("src.desk.lead.start_desk_run", start)
    args = {"prompt": "Review MSFT.US", "preset_name": EQUITY, "variables": EQUITY_VARIABLES}
    alias = json.loads(swarm_tool.SwarmTool(policy=registry.policy, session_id="desk-agent").execute(**args))
    canonical = json.loads(swarm_tool.RunDeskTool(policy=registry.policy, session_id="desk-agent").execute(**args))
    assert alias == canonical
    assert alias["status"] == "pending"
    assert alias["run_id"] == "lead-run"
    assert alias["panel_url"] == "/desk/runs/lead-run"
    assert len(starts) == 2 and starts[0] == starts[1]
    assert starts[0][1] == "desk-agent"
    assert "MSFT.US" in starts[0][0].goal and starts[0][0].identity_request == ""


def test_swarm_tool_scrubs_the_request_before_lead_launch(monkeypatch, caplog):
    """Scrub both extracted and explicit sensitive research text."""
    secret = "synthetic-value-in-ordinary-variable"
    token = "ghp_" + "A" * 36
    starts = []

    def start(playbook, **kwargs):
        starts.append(playbook)
        return "redaction"

    monkeypatch.setattr("src.desk.lead.start_desk_run", start)
    tool = swarm_tool.SwarmTool()
    result = json.loads(tool.execute(
        prompt=f"Review the equity market {token}", preset_name=EQUITY,
        variables={"market": "DEMO-MARKET", "goal": f"Evaluate candidates with password={secret}"},
    ))
    assert result["status"] == "pending"
    playbook, = starts
    assert "DEMO-MARKET" in playbook.goal and "[redacted]" in playbook.goal
    assert all(text not in repr(playbook) + caplog.text + json.dumps(result) for text in (token, secret))


def test_cli_slash_run_returns_the_lead_link(monkeypatch, capsys):
    def start(playbook, **kwargs):
        assert playbook.definition_id == f"builtin/{EQUITY}"
        return "cli-desk"

    monkeypatch.setattr("src.desk.lead.start_desk_run", start)
    assert cli_swarm.dispatch(f"run {EQUITY} {json.dumps(EQUITY_VARIABLES)}") == 0
    assert "cli-desk  /desk/runs/cli-desk" in capsys.readouterr().out


def test_cli_inspect_shows_the_definition_used_by_run(monkeypatch, capsys):
    starts = []
    monkeypatch.setattr("src.desk.lead.start_desk_run", lambda playbook, **kwargs: starts.append(playbook) or "inspect")
    assert cli_swarm.dispatch(f"inspect {EQUITY}") == 0
    inspected = capsys.readouterr().out
    assert cli_swarm.dispatch(f"run {EQUITY} {json.dumps(EQUITY_VARIABLES)}") == 0
    playbook, = starts
    assert playbook.definition_id in inspected
    assert f"revision {playbook.revision}" in inspected


def test_rest_cancels_classic_owned_by_another_runtime(isolated, registry, monkeypatch):
    owner = SwarmRuntime(store=isolated, policy=registry.policy)
    api_runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", api_runtime)
    started = Event()

    def execute(self, run, cancel_event, *_args, **_kwargs):
        run.status = RunStatus.running
        isolated.update_run(run)
        started.set()
        if cancel_event.wait(4):
            run.status = RunStatus.cancelled
            isolated.update_run(run)

    monkeypatch.setattr(SwarmRuntime, "_execute_run", execute)
    run = owner.start_run("research", {"data_request": "data", "analysis_request": "analysis", "report_request": "report"})
    try:
        assert started.wait(4)
        client = TestClient(api_server.app, client=("127.0.0.1", 50000))
        assert client.post(f"/swarm/runs/{run.id}/cancel").json() == {"status": "cancelled"}
        assert isolated.cancel_requested(run.id)
        assert _wait_for_terminal(isolated, run.id).status is RunStatus.cancelled
        assert client.post(f"/swarm/runs/{run.id}/cancel").status_code == 404
    finally:
        owner.cancel_run(run.id)


@pytest.mark.parametrize(("failure", "status", "code"), [
    ("contention", 503, "swarm_cancel_lock_retry"),
    ("reentry", 500, "swarm_cancel_lock_reentry"),
    ("path", 500, "swarm_cancel_lock_unavailable"),
])
def test_rest_cancel_reports_state_lock_failure(isolated, registry, monkeypatch, failure, status, code):
    """Exercise Store lock refusals through REST and verify cancellation is retryable."""
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)
    monkeypatch.setattr(store_module, "_RUN_STATE_LOCK_TIMEOUT_SECONDS", 0.05)
    run = SwarmRun(
        id="active-locked", kind="desk", preset_name=COMMITTEE, status=RunStatus.running,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    run_dir = isolated.create_run(run)
    (run_dir / "lead.json").write_text("{}")
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    url = f"/swarm/runs/{run.id}/cancel"
    if failure == "contention":
        with store_module._lock_run_state(run_dir):
            response = client.post(url)
    elif failure == "reentry":
        # TestClient invokes the handler on its own thread. Reenter the
        # real lock from that thread exactly where the handler requests it.
        request_cancel = isolated.request_cancel

        def reenter(run_id):
            with store_module._lock_run_state(run_dir):
                return request_cancel(run_id)

        with monkeypatch.context() as patch:
            patch.setattr(isolated, "request_cancel", reenter)
            response = client.post(url)
    else:
        lock_path = run_dir / store_module._RUN_STATE_LOCK_FILENAME
        lock_path.mkdir()
        response = client.post(url)
        lock_path.rmdir()
    assert response.status_code == status
    detail = response.json()["detail"]
    assert detail["code"] == code and "lock" in detail["message"].lower()
    assert not isolated.cancel_requested(run.id)
    assert isolated.load_run(run.id) == run
    assert client.post(url).json() == {"status": "cancelled"}
    assert isolated.cancel_requested(run.id)


@pytest.mark.parametrize(("task_status", "terminal"), [
    (TaskStatus.in_progress, "failed"),
    (TaskStatus.completed, "completed"),
    (TaskStatus.cancelled, "cancelled"),
])
def test_classic_projected_terminal_cannot_be_cancelled(isolated, registry, monkeypatch, task_status, terminal):
    """MCP and REST honor terminal status reconstructed from the same archive."""
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)
    task = SwarmTask(id="step", agent_id="analyst", prompt_template="Local research")
    run = SwarmRun(
        id="terminal", preset_name="research", status=RunStatus.running, tasks=[task],
        created_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
    )
    run_dir = isolated.create_run(run)
    TaskStore(run_dir).save_task(task.model_copy(update={"status": task_status}))
    before = {path: path.read_bytes() for path in run_dir.rglob("*") if path.is_file()}

    assert json.loads(mcp_server.get_swarm_status(run.id))["status"] == terminal

    def unexpected_cancel(_run_id):
        pytest.fail("Terminal run reached its in-process cancellation callback")

    monkeypatch.setattr(runtime, "cancel_run", unexpected_cancel)
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    response = client.post(f"/swarm/runs/{run.id}/cancel")
    assert response.status_code == 404
    assert response.json() == {"detail": f"No active run {run.id}"}
    assert json.loads(mcp_server.cancel_swarm(run.id)) == {
        "status": "error", "error": "Run already finished", "run_id": run.id, "run_status": terminal,
    }
    assert not isolated.cancel_requested(run.id)
    assert {path: path.read_bytes() for path in run_dir.rglob("*") if path.is_file()} == before


def test_legacy_dag_archive_downloads_without_permitting_cancel(isolated, monkeypatch, capsys):
    from cli.commands import swarm_runtime

    run = SwarmRun(
        id="archived-desk", kind="desk", preset_name=COMMITTEE, status=RunStatus.running,
        created_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
    )
    directory = isolated.create_run(run)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", SwarmRuntime(store=isolated, policy=ToolPolicy.from_config(get_env_config())))
    monkeypatch.setattr(swarm_runtime.common, "SWARM_DIR", isolated.base_dir)
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    assert client.get(f"/swarm/runs/{run.id}").status_code == 200
    assert client.post(f"/swarm/runs/{run.id}/cancel").status_code == 404
    assert json.loads(mcp_server.cancel_swarm(run.id))["status"] == "error"
    assert swarm_runtime.cmd_swarm_cancel(run.id) == 1
    assert json.loads(mcp_server.reap_stale_runs()) == {"reaped": []}
    assert isolated.load_run(run.id).status is RunStatus.running
    assert not isolated.cancel_requested(run.id)
    assert not (directory / "lead.json").exists()

    run.final_report = "Archived Markdown"
    run.status = RunStatus.completed
    isolated.update_run(run)
    response = client.get(f"/api/desk/runs/{run.id}/report")
    assert response.status_code == 200
    assert response.text == "Archived Markdown"
    assert "attachment" in response.headers["content-disposition"]
    assert "not found or already finished" in capsys.readouterr().out
