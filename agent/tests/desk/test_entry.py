"""Offline Desk execution through the compatibility entry points."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import mcp_server
import pytest
from fastapi.testclient import TestClient

import api_server
import cli.commands.swarm as cli_swarm
import src.api.swarm_routes as swarm_routes
import src.desk.entry as entry
import src.tools.swarm_tool as swarm_tool
from src.desk.runner import run_desk
from src.providers.session_context import current_llm_session_id
from src.swarm.models import RunStatus
from src.swarm.runtime import SwarmRuntime

from .test_e2e import COMMITTEE, EQUITY, VARIABLES, _setup
from .test_e2e import isolated as isolated
from .test_e2e import registry as registry


@pytest.fixture
def toggles(tmp_path, monkeypatch):
    """Use T's live schema without editing its packaged family index."""
    config = tmp_path / "desk.yaml"
    families = tmp_path / "families.yaml"
    families.write_text(f"{EQUITY}: 权益与事件\n", encoding="utf-8")
    monkeypatch.setattr(entry, "_CONFIG_PATH", config)
    monkeypatch.setattr(entry, "_FAMILIES_PATH", families)
    monkeypatch.delenv("VIBE_TRADING_DESK_FAMILIES", raising=False)
    return config, families


@pytest.mark.parametrize(("configured", "override", "rollback", "mapped", "is_desk"), [
    ("classic", None, False, True, False),
    ("desk", None, False, True, True),
    ("classic", "desk", False, True, True),
    ("desk", "classic", False, True, False),
    ("desk", "desk", True, True, False),
    ("desk", "desk", False, False, False),
])
def test_dispatch_modes(toggles, monkeypatch, configured, override, rollback, mapped, is_desk):
    """Engine choice honors the file, environment, rollback and unknown family behavior."""
    config, families = toggles
    config.write_text(
        f"families: {{权益与事件: {configured}}}\npreview: true\nrollback_to_classic: {str(rollback).lower()}\n",
        encoding="utf-8",
    )
    if not mapped:
        families.unlink()
        config.unlink()
    if override is not None:
        monkeypatch.setenv("VIBE_TRADING_DESK_FAMILIES", json.dumps({"权益与事件": override}))
    runtime = SimpleNamespace(start_run=lambda *args, **kw: "classic", _store=None, policy=None)
    monkeypatch.setattr(entry, "start_desk_run", lambda *args, **kw: "desk")
    assert entry.start_swarm_run(runtime, EQUITY, VARIABLES) == ("desk" if is_desk else "classic")


def _wait_for_terminal(store, run_id):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        run = store.load_run(run_id)
        if run is not None and run.status in (RunStatus.completed, RunStatus.failed, RunStatus.cancelled):
            return run
        sleep(0.01)
    pytest.fail(f"Desk run {run_id} did not reach a terminal state")


@pytest.fixture
def offline_entry(toggles, isolated, registry, monkeypatch):
    """Host the real built-in graph with the e2e test's frozen data and scripted client."""
    config, _ = toggles
    config.write_text("families: {权益与事件: desk}\npreview: true\nrollback_to_classic: false\n", encoding="utf-8")
    definition, scripts = _setup(EQUITY, isolated)
    monkeypatch.setattr(entry, "load_definition", lambda reference: definition)
    monkeypatch.setattr(mcp_server, "_get_registry", lambda: registry)
    monkeypatch.setattr(swarm_tool, "_POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", SwarmRuntime(store=isolated, policy=registry.policy))
    monkeypatch.setattr("cli.commands.swarm_runtime.common.SWARM_DIR", isolated.base_dir)

    def classic_unexpected(*args, **kwargs):
        pytest.fail("Enabled family reached the classic runtime")

    monkeypatch.setattr(SwarmRuntime, "start_run", classic_unexpected)
    monkeypatch.setattr(entry, "start_desk_run", partial(
        entry.start_desk_run, registry=registry, model_client=scripts, initial_fetch=scripts.initial,
        refetch_fetch=scripts.late,
    ))
    return scripts


def test_agent_tool_runs_desk_in_legacy_envelope(offline_entry, registry):
    """Agent gets the old result fields and a marked started card before its live events."""
    events = []
    tool = swarm_tool.SwarmTool(
        policy=registry.policy, session_id="desk-agent", event_callback=lambda *event: events.append(event),
    )
    result = json.loads(tool.execute(prompt="Review the equity market", preset_name=EQUITY, variables=VARIABLES))
    assert result["status"] == "completed"
    assert result["preset"] == EQUITY and result["auto_variables"] == VARIABLES
    assert result["tasks"] and "[evidence:" in result["final_report"]
    assert set(result["token_usage"]) == {"total_input_tokens", "total_output_tokens", "token_source"}
    start, *rest = events
    assert start[0] == "swarm.started" and start[1]["kind"] == "desk" and start[1]["preview"] is True
    assert rest and all(event[1]["run_id"] == result["run_id"] for event in rest)


def test_mcp_start_status_and_result(offline_entry, isolated):
    """MCP start_only, status and report use their existing run ID and envelopes."""
    started = json.loads(asyncio.run(mcp_server.run_swarm(EQUITY, VARIABLES, start_only=True)))
    assert started["status"] in {"pending", "running", "completed"}
    assert started["preset"] == EQUITY and started["timed_out"] is False
    run = _wait_for_terminal(isolated, started["run_id"])
    status = json.loads(mcp_server.get_swarm_status(run.id))
    result = json.loads(mcp_server.get_run_result(run.id))
    assert run.kind == "desk" and status["status"] == "completed"
    assert result["ready"] is True and result["final_report"] == run.final_report


def test_rest_start_and_read_card(offline_entry, isolated, toggles):
    """REST keeps its launch envelope and adds preview metadata on Desk run cards."""
    with TestClient(api_server.app) as client:
        response = client.post("/swarm/runs", json={"preset_name": EQUITY, "user_vars": VARIABLES})
        assert response.status_code == 200
        started = response.json()
        assert set(started) == {"id", "status", "preset_name"}
        assert started["status"] == "pending" and started["preset_name"] == EQUITY
        run = _wait_for_terminal(isolated, started["id"])
        config, _ = toggles
        config.write_text("families: {}\npreview: false\nrollback_to_classic: true\n", encoding="utf-8")
        detail = client.get(f"/swarm/runs/{run.id}").json()
        summary = next(row for row in client.get("/swarm/runs").json() if row["id"] == run.id)
        assert detail["final_report"] == run.final_report and detail["status"] == "completed"
        for card in (detail, summary):
            assert card["kind"] == "desk" and card["preview"] is True


def test_cli_slash_run_uses_desk(offline_entry, isolated):
    """The interactive slash handler selects Desk via the same runtime path."""
    assert cli_swarm.dispatch(f"run {EQUITY} {json.dumps(VARIABLES)}") == 0
    (run,) = isolated.list_runs()
    assert run.kind == "desk" and run.status is RunStatus.completed


def test_cancel_running_desk_through_shared_store(offline_entry, isolated, monkeypatch):
    """A foreign compatibility caller cancels even while the node model is blocked."""
    started, release, returned = Event(), Event(), Event()
    complete = offline_entry.complete

    def blocked(request):
        if request.node.node_id == "macro":
            started.set()
            release.wait(5)
            returned.set()
        return complete(request)

    monkeypatch.setattr(offline_entry, "complete", blocked)
    payload = json.loads(asyncio.run(mcp_server.run_swarm(EQUITY, VARIABLES, start_only=True)))
    try:
        assert started.wait(4)
        assert json.loads(mcp_server.cancel_swarm(payload["run_id"]))["status"] == "cancel_requested"
        run = _wait_for_terminal(isolated, payload["run_id"])
        assert run.status is RunStatus.cancelled
        assert isolated.cancel_requested(run.id)
        assert json.loads(mcp_server.get_run_result(run.id))["ready"] is True
    finally:
        release.set()
        assert returned.wait(4)


def test_migration_failure_leaves_selected_start_available(monkeypatch, caplog, toggles):
    """Startup calls the optional migration, warning if it fails."""
    config, _ = toggles
    config.write_text("families: {}\npreview: true\nrollback_to_classic: true\n", encoding="utf-8")

    def failing_migration():
        raise ValueError("migration failed")

    monkeypatch.setattr(entry, "import_module", lambda name: SimpleNamespace(
        ensure_user_presets_migrated=failing_migration,
    ))
    assert entry.start_swarm_run(SimpleNamespace(start_run=lambda *args: "classic"), EQUITY, VARIABLES) == "classic"
    assert "Desk user-preset migration failed" in caplog.text


def test_enabled_historical_desk_requires_frozen_collectors(toggles, isolated, registry, monkeypatch):
    """The selected Desk arm refuses to dispatch live fetches for a historical cutoff."""
    config, _ = toggles
    config.write_text("families: {权益与事件: desk}\npreview: true\nrollback_to_classic: false\n", encoding="utf-8")
    definition, scripts = _setup(EQUITY, isolated)
    monkeypatch.setattr(entry, "load_definition", lambda _reference: definition)
    monkeypatch.setattr(entry, "start_desk_run", partial(entry.start_desk_run, registry=registry, model_client=scripts))
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    with pytest.raises(ValueError, match="Historical Desk runs require frozen collectors"):
        entry.start_swarm_run(runtime, EQUITY, VARIABLES)
    assert isolated.list_runs() == []


def test_session_context_survives_parallel_debate(isolated, registry, monkeypatch):
    """Both independent debate workers inherit the owning LLM session."""
    definition, scripts = _setup(COMMITTEE, isolated)
    scripted_completion = scripts.complete

    def complete(request):
        assert current_llm_session_id() == "desk-debate"
        return scripted_completion(request)

    monkeypatch.setattr(scripts, "complete", complete)
    pending = run_desk(
        definition, variables=VARIABLES, store=isolated, registry=registry, session_id="desk-debate",
        initial_fetch=scripts.initial, refetch_fetch=scripts.late, model_client=scripts, background=True,
    )
    assert _wait_for_terminal(isolated, pending.id).status is RunStatus.completed
    assert len([call for call in scripts.calls if call.side is not None]) == 4
