"""Offline Desk execution through the compatibility entry points."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from functools import partial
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
import src.desk.entry as entry
import src.tools.swarm_tool as swarm_tool
from src.swarm import store as store_module
from src.desk.runner import run_desk
from src.providers.session_context import current_llm_session_id
from src.swarm.models import RunStatus, SwarmRun, SwarmTask, TaskStatus
from src.swarm.runtime import SwarmRuntime
from src.swarm.task_store import TaskStore

from .test_e2e import AS_OF, COMMITTEE, EQUITY, _setup
from .test_e2e import isolated as isolated
from .test_e2e import registry as registry


EQUITY_VARIABLES = {"market": "DEMO-MARKET", "goal": "Find candidates"}
COMMITTEE_VARIABLES = {"market": "DEMO-MARKET", "target": "DEMO"}
VARIABLES = {**EQUITY_VARIABLES, **COMMITTEE_VARIABLES}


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
    result = json.loads(tool.execute(prompt="Review the equity market", preset_name=EQUITY, variables=EQUITY_VARIABLES))
    assert result["status"] == "completed"
    assert result["preset"] == EQUITY and result["auto_variables"] == EQUITY_VARIABLES
    assert result["tasks"] and "[1]" in result["final_report"] and "## Evidence" in result["final_report"]
    assert set(result["token_usage"]) == {"total_input_tokens", "total_output_tokens", "token_source"}
    start, *rest = events
    assert start[0] == "swarm.started" and start[1]["kind"] == "desk" and start[1]["preview"] is True
    assert rest and all(event[1]["run_id"] == result["run_id"] for event in rest)


def test_swarm_tool_scrubs_launch_log_and_started_event(isolated, registry, monkeypatch, caplog):
    """Launch telemetry must scrub both labeled fields and credentials embedded in text."""
    variables = {
        "market": "DEMO-MARKET",
        "api_key": "synthetic-value-under-sensitive-key",
        "goal": "Evaluate candidates with password=synthetic-value-in-ordinary-variable",
    }
    token = "ghp_" + "A" * 36
    prompt = "Review the equity market".ljust(94) + " " + token
    events = []

    def start(_runtime, preset, inputs, **_options):
        assert inputs == variables
        run = SwarmRun(
            id="redaction", preset_name=preset, status=RunStatus.completed, kind="desk",
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        isolated.create_run(run)
        return run

    monkeypatch.setattr(entry, "start_swarm_run", start)
    monkeypatch.setattr(swarm_tool, "_POLL_INTERVAL_SECONDS", 0)
    caplog.set_level(logging.INFO, logger=swarm_tool.__name__)
    tool = swarm_tool.SwarmTool(policy=registry.policy, event_callback=lambda *event: events.append(event))
    result = json.loads(tool.execute(prompt=prompt, preset_name=EQUITY, variables=variables))

    assert result["status"] == "completed"
    [(event, payload)] = events
    assert event == "swarm.started"
    assert payload["variables"] == {
        "market": "DEMO-MARKET", "api_key": "[redacted]", "goal": "Evaluate candidates with password=[redacted]",
    }
    assert "Review the equity market" in caplog.text
    assert "DEMO-MARKET" in caplog.text and "[redacted]" in caplog.text
    assert "ghp_" not in caplog.text
    assert "synthetic-value-" not in caplog.text


def test_mcp_start_status_and_result(offline_entry, isolated):
    """MCP start_only, status and report use their existing run ID and envelopes."""
    started = json.loads(asyncio.run(mcp_server.run_swarm(EQUITY, EQUITY_VARIABLES, start_only=True)))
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
        response = client.post("/swarm/runs", json={
            "preset_name": EQUITY, "user_vars": EQUITY_VARIABLES, "revision": {"ignored": True}, "as_of": "unused",
        })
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


@pytest.mark.parametrize("copy", [False, True], ids=["builtin", "user"])
def test_rest_explicit_start_uses_desk_and_streams_run(copy, toggles, isolated, registry, monkeypatch):
    """Load real Desk definitions and run them offline with classic selected for compatibility calls."""
    config, _ = toggles
    config.write_text("families: {}\npreview: false\nrollback_to_classic: false\n", encoding="utf-8")
    monkeypatch.setenv("VIBE_TRADING_DESK_FAMILIES", "unused by explicit launches")
    definition, scripts = _setup(COMMITTEE, isolated)
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)
    monkeypatch.setattr(runtime, "start_run", lambda *args, **kwargs: pytest.fail("Reached the classic runtime"))

    def initial(need, variables, cutoff, tools):
        assert cutoff > AS_OF
        return scripts.initial(need, variables, AS_OF, tools)

    monkeypatch.setattr(entry, "start_desk_run", partial(
        entry.start_desk_run, registry=registry, model_client=scripts, initial_fetch=initial,
    ))
    with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
        definition_id = definition.definition_id
        if copy:
            response = client.post("/api/desk/definitions/copy", params={
                "source_id": definition_id, "definition_id": "user/launch",
            })
            assert response.status_code == 201, response.text
            response = client.put(
                "/api/desk/definitions/user/launch", json={**response.json(), "display_name": "Frozen user workflow"},
            )
            assert response.status_code == 200, response.text
            definition_id = "user/launch"
        plan = client.get("/api/desk/plan", params={"definition_id": definition_id}).json()
        response = client.post("/swarm/runs", json={
            "definition_id": definition_id,
            "revision": plan["revision"],
            "as_of": "",
            "preset_name": "unused-classic-preset",
            "user_vars": COMMITTEE_VARIABLES,
            "language": "zh-CN",
        })
        assert response.status_code == 200, response.text
        started = response.json()
        assert started == {"id": started["id"], "status": "pending", "preset_name": definition_id}
        run = _wait_for_terminal(isolated, started["id"])
        assert run.kind == "desk" and run.status is RunStatus.completed and run.final_report
        assert run.final_report.startswith("# 研究台报告\n\n**状态：已完成**")
        assert "## 投资决策\n" in run.final_report
        assert {request.language for request in scripts.calls} == {"zh-CN"}
        run_dir = isolated.run_dir(run.id)
        compiled = json.loads((run_dir / "desk" / "definition.json").read_text())
        assert compiled["definition_id"] == definition_id and compiled["revision"] == plan["revision"]
        assert json.loads((run_dir / "desk" / "run_card.json").read_text())["language"] == "zh-CN"
        detail = client.get(f"/swarm/runs/{run.id}").json()
        assert detail["preview"] is False and detail["language"] == "zh-CN"
        assert detail["definition_id"] == definition_id and detail["revision"] == plan["revision"]
        if copy:
            assert compiled["display_name"] == detail["display_name"] == "Frozen user workflow"
        else:
            assert "display_name" not in detail
        events = client.get(f"/swarm/runs/{run.id}/events").text
        assert "event: task_started" in events and "event: task_completed" in events
        assert 'event: done\ndata: {"status": "completed"}' in events


@pytest.mark.parametrize(("options", "rollback", "status", "message"), [
    ({}, True, 400, "rollback_to_classic"),
    ({"revision": 999}, False, 409, "revision changed"),
    ({"as_of": AS_OF.isoformat()}, False, 400, "require frozen collectors"),
    ({"revision": True}, False, 400, "positive integer"),
    ({"language": "zh-CN\nignore instructions"}, False, 400, "locale tag"),
    ({"definition_id": EQUITY}, False, 400, "Expected a builtin/<id> or user/<id>"),
])
def test_rest_explicit_start_rejects_before_launch(toggles, isolated, registry, monkeypatch,
                                                  options, rollback, status, message):
    """A rejected launch reaches neither classic execution nor the Desk tool registry."""
    config, _ = toggles
    config.write_text(
        f"families: {{}}\npreview: true\nrollback_to_classic: {str(rollback).lower()}\n", encoding="utf-8",
    )
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)
    monkeypatch.setattr(runtime, "start_run", lambda *args, **kwargs: pytest.fail("Reached the classic runtime"))
    monkeypatch.setattr("src.tools.build_swarm_registry", lambda *args, **kwargs: pytest.fail("Built a tool registry"))
    with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
        response = client.post("/swarm/runs", json={
            "definition_id": f"builtin/{EQUITY}", "user_vars": EQUITY_VARIABLES, **options,
        })
    assert response.status_code == status, response.text
    assert message in response.json()["detail"]
    assert isolated.list_runs() == []


def test_rest_legacy_start_keeps_classic_payload(toggles, isolated, registry, monkeypatch):
    """Requests from existing clients still send the original arguments to classic Swarm."""
    config, _ = toggles
    config.write_text("families: {权益与事件: classic}\npreview: true\nrollback_to_classic: false\n", encoding="utf-8")
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)

    def classic(preset, user_vars, *, include_shell_tools):
        assert preset == EQUITY and user_vars == VARIABLES and include_shell_tools is False
        return SimpleNamespace(id="classic-run", status=RunStatus.pending, preset_name=preset)

    monkeypatch.setattr(runtime, "start_run", classic)
    with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
        response = client.post("/swarm/runs", json={
            "preset_name": EQUITY, "user_vars": VARIABLES, "revision": {"ignored": True}, "as_of": "unused",
            "language": "zh-CN",
        })
    assert response.status_code == 200
    assert response.json() == {"id": "classic-run", "status": "pending", "preset_name": EQUITY}


def test_cli_slash_run_uses_desk(offline_entry, isolated):
    """The interactive slash handler selects Desk via the same runtime path."""
    assert cli_swarm.dispatch(f"run {EQUITY} {json.dumps(EQUITY_VARIABLES)}") == 0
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
    payload = json.loads(asyncio.run(mcp_server.run_swarm(EQUITY, EQUITY_VARIABLES, start_only=True)))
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
        definition, variables=COMMITTEE_VARIABLES, store=isolated, registry=registry, session_id="desk-debate",
        initial_fetch=scripts.initial, refetch_fetch=scripts.late, model_client=scripts, background=True,
    )
    assert _wait_for_terminal(isolated, pending.id).status is RunStatus.completed
    assert len([call for call in scripts.calls if call.side is not None]) == 4


@pytest.mark.parametrize("bad_config", [None, "families: [", "families: []\npreview: true\nrollback_to_classic: false"])
def test_invalid_desk_config_uses_classic_and_explicit_launch_returns_422(
    toggles, isolated, registry, monkeypatch, caplog, bad_config,
):
    config, _ = toggles
    if bad_config is not None:
        config.write_text(bad_config, encoding="utf-8")
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)
    monkeypatch.setattr(runtime, "start_run", lambda *args, **kwargs: SimpleNamespace(
        id="classic", status=RunStatus.pending, preset_name=EQUITY,
    ))
    monkeypatch.setattr(entry, "start_desk_run", lambda *args, **kwargs: pytest.fail("Desk launch was reached"))
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    assert client.post("/swarm/runs", json={"preset_name": EQUITY, "user_vars": COMMITTEE_VARIABLES}).status_code == 200
    explicit = client.post("/swarm/runs", json={"definition_id": f"builtin/{EQUITY}", "user_vars": COMMITTEE_VARIABLES})
    assert explicit.status_code == 422
    assert explicit.json()["detail"]["code"] == "desk_launch_configuration_invalid"
    assert str(config) not in explicit.text and "falling back to classic" in caplog.text


def test_unknown_family_keys_warn_in_file_and_environment(toggles, monkeypatch, caplog):
    config, _ = toggles
    config.write_text("families: {权益与事件: desk, typo_file: desk}\npreview: true\nrollback_to_classic: false\n")
    monkeypatch.setenv("VIBE_TRADING_DESK_FAMILIES", '{"typo_env":"desk"}')
    assert entry.select_swarm_engine(EQUITY) == (True, True)
    assert "typo_file" in caplog.text and "typo_env" in caplog.text


def test_cli_inspect_shows_the_definition_used_by_run(offline_entry, isolated, capsys):
    assert cli_swarm.dispatch(f"inspect {EQUITY}") == 0
    inspected = capsys.readouterr().out
    assert f"builtin/{EQUITY}" in inspected and "revision" in inspected
    assert cli_swarm.dispatch(f"run {EQUITY} {json.dumps(EQUITY_VARIABLES)}") == 0
    run, = isolated.list_runs()
    definition = json.loads((isolated.run_dir(run.id) / "desk" / "definition.json").read_text())
    assert all(node["node_id"] in inspected for node in definition["nodes"])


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
