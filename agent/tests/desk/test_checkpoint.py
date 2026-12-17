"""Exercise run forks through the Desk model driver, event store and evidence ledger."""

import json
from dataclasses import replace

import pytest
from src.config.accessor import reset_env_config

from src.desk import lead
from src.desk.checkpoint import retry_run
from src.desk.contracts import ExecutionSettings
from src.desk.lead_attempts import latest_attempts
from .test_lead import _answer, _await_finish, _call, _playbook, _provider, _step, _tool_message, sandbox as sandbox


def _partial(store, monkeypatch, *, blind=None):
    steps = (
        replace(_step("first", blind=blind), execution=ExecutionSettings(max_iterations=4)),
        _step("second", after=() if blind else ("first",), blind=blind),
    )

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            if _tool_message(messages) is None:
                return _call("delegate", steps=["first", "second"], blind=bool(blind))
            return _answer("## Findings\n\nNeed another review.")
        if "Assignment: first" in str(messages):
            if _tool_message(messages) is None:
                return _call("get_stock_news")
            return _answer("Original research [E1].")
        raise ValueError("simulated interruption")

    _provider(monkeypatch, script)
    src = lead.start_desk_run(_playbook(*steps), as_of=None, budget=lead.RunBudget(), origin_session="owner")
    view = _await_finish(store, src)
    assert view.missing_steps == ("second",), (view.error, view.subtasks)
    return src


@pytest.mark.parametrize("blind", [None, "debate"])
def test_resume_keeps_answers_and_only_retries_missing_steps(sandbox, monkeypatch, blind):
    source = _partial(sandbox, monkeypatch, blind=blind)
    original = sandbox.read_events(source)
    first = latest_attempts(original)["first"]
    calls = []

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            if _tool_message(messages) is None:
                return _call("delegate", steps=["first", "second"], blind=bool(blind))
            return _answer("## Findings\n\nReviewed.")
        calls.append(messages[-1]["content"])
        return _answer("Reviewed.")

    _provider(monkeypatch, script)
    fork = retry_run(sandbox, source, resume=True)
    view = _await_finish(sandbox, fork)
    assert fork != source and view.status == "complete", (view.error, view.subtasks)
    assert view.origin_session == "owner"
    assert len(calls) == 1 and "Assignment: second" in calls[0]
    assert ("Original research" in calls[0]) is (blind is None)
    attempts = latest_attempts(sandbox.read_events(fork))
    assert attempts["first"]["attempt_id"] == first["attempt_id"]
    assert attempts["first"]["reused_from"] == source
    assert attempts["first"]["evidence_ids"] == first["evidence_ids"]
    assert sandbox.read_events(source) == original
    with pytest.raises(ValueError, match="completed"):
        retry_run(sandbox, fork, resume=True)


def test_corrupt_checkpoint_refuses_resume_but_clean_retry_starts_over(sandbox, monkeypatch):
    source = _partial(sandbox, monkeypatch)
    base = sandbox.run_dir(source)
    path = base / "desk/ledger.json"
    state = json.loads(path.read_text())
    state["snapshots"][-1]["snapshot_id"] = "tampered"
    path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="hash mismatch"):
        retry_run(sandbox, source, resume=True)
    retry = retry_run(sandbox, source)
    _await_finish(sandbox, retry)
    assert latest_attempts(sandbox.read_events(source))["first"]["attempt_id"] != (
        latest_attempts(sandbox.read_events(retry))["first"]["attempt_id"]
    )
    (base / "checkpoint.json").write_text("{}")
    with pytest.raises(ValueError, match="Invalid Desk checkpoint"):
        retry_run(sandbox, source)


def test_resume_routes_and_session_scope(sandbox, monkeypatch):
    from fastapi.testclient import TestClient

    import api_server
    import mcp_server
    from src.api import desk_run_routes
    from src.run_store import store
    from src.tools.desk_runs_tool import desk_runs

    source = _partial(sandbox, monkeypatch)
    monkeypatch.setattr(store, "swarm_runs_root", lambda: sandbox.base_dir)
    monkeypatch.setattr(desk_run_routes, "_get_run_store", lambda: sandbox)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    assert json.loads(desk_runs("resume", source, origin_session="other"))["status"] == "error"
    assert client.get(f"/api/desk/runs/{source}").json()["can_resume"]
    assert client.post(f"/swarm/runs/{source}/retry?resume=true").status_code == 404
    response = client.post(f"/api/desk/runs/{source}/retry?resume=true")
    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    view = _await_finish(sandbox, new_id)
    assert view.subtasks[0]["reused_from"] == source
    payload = client.get(f"/api/desk/runs/{new_id}").json()["lead"]
    assert payload["subtasks"][0]["tokens_used"] == 0
    for result in (json.loads(desk_runs("resume", source, origin_session="owner")),
                   json.loads(mcp_server.desk_runs("resume", source))):
        assert "run_id" in result, result
        assert _await_finish(sandbox, result["run_id"]).subtasks[0]["reused_from"] == source


def test_resume_restores_verified_files_and_rejects_changed_exports(sandbox, monkeypatch):
    flags = {"interrupt": True}

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=["producer", "review"])
            return _answer("## Findings\n\nResearch complete.")
        if "Assignment: producer" in str(messages):
            if result is None:
                assert "requested_output_files" in str(messages)
                return _call("write_file", path="notes.py", content="value = 17\n")
            return _answer("Research file written.")
        if flags["interrupt"]:
            raise ValueError("simulated interruption")
        return _answer("Reviewed.")

    steps = (
        _step("producer"),
        replace(_step("review", after=("producer",)),
                handoffs=({"source": "producer", "path": "notes.py", "copy_to": "source.py", "execution": False},)),
    )
    _provider(monkeypatch, script)
    source = lead.start_desk_run(_playbook(*steps), as_of=None, budget=lead.RunBudget())
    original = _await_finish(sandbox, source)
    assert original.missing_steps == ("review",), original.subtasks
    flags["interrupt"] = False
    resumed = retry_run(sandbox, source, resume=True)
    view = _await_finish(sandbox, resumed)
    assert not view.missing_steps, view.subtasks
    restored = sandbox.run_dir(resumed) / "nodes" / view.subtasks[-1]["attempt_id"] / "source.py"
    assert restored.read_text() == "value = 17\n"
    file = sandbox.run_dir(source) / "nodes/.handoffs" / original.subtasks[0]["artifacts"][0]["archive"]
    file.write_text("changed")
    with pytest.raises(ValueError, match="snapshot changed"):
        retry_run(sandbox, source, resume=True)


def test_migrated_presets_tools_have_actual_registry_or_scoped_adapter():
    from pathlib import Path

    import yaml
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from .test_lead import _BUILD_DESK_REGISTRY

    root = Path(__file__).resolve().parents[1] / "fixtures/swarm_presets"
    tools = {name for path in root.glob("*.yaml") for agent in yaml.safe_load(path.read_text())["agents"]
             for name in agent.get("tools", [])}
    assert len(tools) >= 25
    scoped = {"edit_file", "write_file", "bash", "load_skill"}
    registry = _BUILD_DESK_REGISTRY(tools - scoped, policy=ToolPolicy.from_config(get_env_config()))
    assert tools - scoped - set(registry.tool_names) == set()


def test_agent_can_compose_a_file_dependency(isolated):
    from src.desk import entry
    from src.tools.desk_tool import RunDeskTool
    from .test_compose import _proposal

    plan = _proposal()
    plan["seats"][2].update(execution={"max_iterations": 3}, handoffs=[
        {"source": "risk", "path": "returns.csv", "copy_to": "audit/returns.csv", "execution": True},
    ])
    receipt = json.loads(RunDeskTool().execute(action="compose", prompt="Compare ETFs", proposal=plan))
    assert receipt["status"] == "saved", receipt
    book, _ = entry.prepare_desk_playbook(receipt["preset_name"], {}, revision=1)
    assert book.steps[2].execution.max_iterations == 3
    assert book.steps[2].handoffs == tuple(plan["seats"][2]["handoffs"])


def test_old_swarm_archive_resumes_without_current_preset(sandbox, monkeypatch):
    from src.run_store import store
    from src.tools.desk_runs_tool import desk_runs
    from src.run_store.models import RunStatus, SwarmAgentSpec, SwarmRun, SwarmTask, TaskStatus

    run = SwarmRun(
        id="legacy", session_id="owner", preset_name="retired-research", created_at="2026-12-01T00:00:00Z", status=RunStatus.failed,
        agents=[SwarmAgentSpec(id="analyst", role="Data", system_prompt="Review carefully.")],
        tasks=[
            SwarmTask(id="done", agent_id="analyst", prompt_template="Collect", status=TaskStatus.completed,
                      summary="Old completed note.", artifacts=["artifacts/analyst/done/old.csv"]),
            SwarmTask(id="review", agent_id="analyst", prompt_template="Review", status=TaskStatus.failed,
                      depends_on=["done"], input_from={"data": {"task": "done", "files": [
                          {"path": "old.csv", "copy_to": "audit.csv"},
                      ]}}),
        ],
    )
    directory = sandbox.create_run(run)
    raw = directory / "artifacts/analyst/done/old.csv"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text("value\n7\n")
    calls = []

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            if _tool_message(messages) is None:
                return _call("delegate", steps=["task-review"])
            return _answer("## Findings\n\nReviewed.")
        calls.append(messages[-1]["content"])
        return _answer("Reviewed.")

    _provider(monkeypatch, script)
    monkeypatch.setattr(store, "swarm_runs_root", lambda: sandbox.base_dir)
    assert json.loads(desk_runs("resume", run.id, origin_session="other"))["status"] == "error"
    new_id = json.loads(desk_runs("resume", run.id, origin_session="owner"))["run_id"]
    view = _await_finish(sandbox, new_id)
    assert not view.missing_steps, (view.error, view.subtasks)
    assert len(calls) == 1 and "Old completed note" in calls[0]
    restored = sandbox.run_dir(new_id) / "nodes" / view.subtasks[-1]["attempt_id"] / "audit.csv"
    assert restored.read_bytes() == raw.read_bytes()
    assert sandbox.load_run(run.id).status == RunStatus.failed
