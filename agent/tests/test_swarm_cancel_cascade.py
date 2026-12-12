"""Swarm cancellation during a turn and by run ID after the tool returns."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json
import threading
from datetime import datetime, timezone

import pytest

import src.swarm.runtime as rt
import src.swarm.store as store_mod
from src.swarm.models import (
    RunStatus,
    SwarmAgentSpec,
    SwarmRun,
    SwarmTask,
    WorkerResult,
)
from src.tools.swarm_tool import SwarmTool



def _indexed_run_ids(rt, session_id: str) -> list[str]:
    """Read the in-process cancel index that ``cancel_indexed_run`` consults."""
    with rt._ACTIVE_RUNS_LOCK:
        return [rid for rid, (sid, _) in rt._ACTIVE_RUNS.items() if sid == session_id]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _running_run(run_id: str = "r-cancel") -> SwarmRun:
    agent = SwarmAgentSpec(
        id="analyst",
        role="Analyst",
        system_prompt="x",
        timeout_seconds=300,
    )
    task = SwarmTask(id="t1", agent_id="analyst", prompt_template="do x")
    run = SwarmRun(
        id=run_id,
        preset_name="demo",
        created_at=_iso(datetime.now(timezone.utc)),
        agents=[agent],
        tasks=[task],
    )
    run.status = RunStatus.running
    return run


@pytest.fixture(autouse=True)
def _clean_index():
    """Keep the module-level run index from leaking between tests."""
    rt._ACTIVE_RUNS.clear()
    yield
    rt._ACTIVE_RUNS.clear()


# ---------------------------------------------------------------------------
# 1. Classic index lifetime and independent Desk launch
# ---------------------------------------------------------------------------


def test_desk_launch_does_not_bind_the_conversation_cancel_flag(monkeypatch):
    seen = []

    def start(playbook, *, as_of, budget, origin_session, identity_snapshot):
        assert identity_snapshot is None
        seen.append((playbook.definition_id, origin_session))
        return "desk-independent"

    monkeypatch.setattr("src.desk.lead.start_desk_run", start)
    stop = threading.Event()
    stop.set()
    payload = json.loads(SwarmTool(session_id="sess-1", cancel_event=stop).execute(
        prompt="Review NVDA.US with the investment committee",
        variables={"target": "NVDA.US", "market": "US"},
    ))
    assert payload["status"] == "pending"
    assert payload["run_id"] == "desk-independent"
    assert seen == [("builtin/investment_committee", "sess-1")]
    assert _indexed_run_ids(rt, "sess-1") == []


def test_classic_run_stays_indexed_only_while_running(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "_ensure_dotenv", lambda: None)
    monkeypatch.setattr(rt.SwarmRuntime, "_prefetch_grounding_data", lambda *_: None)
    run = _running_run("r-classic")
    monkeypatch.setattr(rt, "build_run_from_preset", lambda *_, **__: run)
    layer_started, finish_layer = threading.Event(), threading.Event()
    threads = []

    def execute_layer(self, **kwargs):
        threads.append(threading.current_thread())
        layer_started.set()
        assert finish_layer.wait(timeout=5)
        return {"t1": WorkerResult(status="completed", summary="Done")}

    monkeypatch.setattr(rt.SwarmRuntime, "_execute_layer", execute_layer)
    store = store_mod.SwarmStore(base_dir=tmp_path)
    runtime = rt.SwarmRuntime(store=store, policy=ToolPolicy.from_config(get_env_config()))
    try:
        assert runtime.start_run("demo", {}, session_id="sess-2").id == run.id
        assert layer_started.wait(timeout=4)
        assert _indexed_run_ids(rt, "sess-2") == [run.id]
    finally:
        finish_layer.set()
        for thread in threads:
            thread.join(timeout=5)
    assert threads and not threads[0].is_alive()
    assert store.load_run(run.id).status == RunStatus.completed
    assert _indexed_run_ids(rt, "sess-2") == []


# ---------------------------------------------------------------------------
# 2. The run index the session uses to reach a run it no longer polls
# ---------------------------------------------------------------------------


def test_cancel_indexed_run_reaches_a_foreign_runtime_run():
    """The HTTP endpoint holds a different SwarmRuntime; the index bridges it."""
    rt.register_active_run("r1", "sess-a", lambda: True)

    assert rt.cancel_indexed_run("r1") is True
    assert rt.cancel_indexed_run("r1") is False


# ---------------------------------------------------------------------------
# 3. Session stop acts on the turn, while explicit swarm stop acts on the run
# ---------------------------------------------------------------------------


class _FakeLoop:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


def _bare_service():
    from src.session.service import SessionService

    service = SessionService.__new__(SessionService)
    service._active_loops = {}
    service._active_tasks = {}
    service._user_cancel_requests = set()
    service._background_handles = {}
    service._shutting_down = False
    return service


def test_cancel_current_only_stops_the_current_turn():
    service = _bare_service()
    loop = _FakeLoop()
    service._active_loops["sess-1"] = loop

    assert service.cancel_current("sess-1") is True
    assert loop.cancelled is True


@pytest.mark.parametrize("has_active_turn", [False, True])
def test_cancel_current_stops_the_swarm_its_turn_started(has_active_turn):
    """Owner decision 2026-11-26: stopping a session also stops a swarm its turn left running."""
    service = _bare_service()
    if has_active_turn:
        service._active_loops["sess-2"] = _FakeLoop()
    stopped = threading.Event()

    def cancel_run():
        stopped.set()
        return True

    rt.register_active_run("detached", "sess-2", cancel_run)
    try:
        assert service.cancel_current("sess-2") is True
        assert stopped.is_set()
        assert rt.cancel_indexed_run("detached") is False  # left the index once signalled
    finally:
        rt.unregister_active_run("detached")


def test_cancel_current_leaves_other_sessions_swarms_running():
    service = _bare_service()
    stopped = threading.Event()
    rt.register_active_run("other", "sess-3", lambda: stopped.set() or True)
    try:
        assert service.cancel_current("sess-2") is False
        assert not stopped.is_set()
    finally:
        rt.unregister_active_run("other")


# ---------------------------------------------------------------------------
# 4. The shared flag wiring the loop and the tool together
# ---------------------------------------------------------------------------


def test_agent_loop_accepts_a_shared_cancel_event():
    """AgentRuntime must reuse the caller's flag, otherwise cancel() cannot reach
    the tools that were built before the loop existed."""
    import inspect

    from src.agent.runtime import AgentRuntime

    signature = inspect.signature(AgentRuntime.__init__)
    assert "cancel_event" in signature.parameters
