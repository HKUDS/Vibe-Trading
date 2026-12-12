"""Regression tests for issue #132 — swarm status visibility & long-run MCP.

Coverage map:

1. ``hydrate_run`` merges live ``tasks/*.json`` and stays side-effect-free.
2. MCP history reads surface live progress and recovered terminal status.
3. ``run_swarm`` supports ``start_only`` and never returns "error" for a
   long-running budget — instead it returns the ``run_id`` so callers
   (or the caller's MCP client, via progress notifications) can pick up.
4. The stale-run reaper uses a per-run threshold (no fixed 1800s) and writes
   ``tasks/*.json`` so the final payload is self-consistent.
5. ``reap_stale_runs`` MCP tool gives users an explicit recovery path that
   does not depend on starting a new run.
6. Layer-boundary snapshot keeps ``run.json`` fresh enough for list_runs.
7. The swarm worker emits ``task_heartbeat`` events while a tool runs so the
   reaper has a precise liveness signal.
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import mcp_server
import src.swarm.runtime as rt
import src.swarm.store as store_mod
import src.swarm.node as worker_mod
from src.swarm.models import (
    RunStatus,
    SwarmAgentSpec,
    SwarmEvent,
    SwarmRun,
    SwarmTask,
    TaskStatus,
)
from src.swarm.store import SwarmStore
from src.swarm.task_store import TaskStore


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _base_run(run_id: str = "r", *, timeout: int = 300, retries: int = 0) -> SwarmRun:
    agent = SwarmAgentSpec(
        id="analyst",
        role="Analyst",
        system_prompt="x",
        timeout_seconds=timeout,
        max_retries=retries,
    )
    task = SwarmTask(id="t1", agent_id="analyst", prompt_template="do x")
    return SwarmRun(
        id=run_id,
        preset_name="demo",
        created_at=_iso(datetime.now(timezone.utc)),
        agents=[agent],
        tasks=[task],
    )


def _run_async(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


# ---------------------------------------------------------------------------
# 1. hydrate_run
# ---------------------------------------------------------------------------


def test_hydrate_run_merges_live_task_files(tmp_path):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.status = RunStatus.running
    store.create_run(run)

    TaskStore(store.run_dir(run.id)).save_task(
        run.tasks[0].model_copy(
            update={"status": TaskStatus.in_progress, "started_at": _iso(datetime.now(timezone.utc))}
        )
    )

    hydrated = store.hydrate_run(store.load_run(run.id))

    assert hydrated.tasks[0].status == TaskStatus.in_progress
    # Side-effect-free: run.json must still show the original pending state.
    assert store.load_run(run.id).tasks[0].status == TaskStatus.pending


def test_hydrate_run_is_noop_without_task_dir(tmp_path):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    store.create_run(run)
    (store.run_dir(run.id) / "tasks").rmdir()

    hydrated = store.hydrate_run(store.load_run(run.id))

    assert hydrated.tasks[0].status == TaskStatus.pending


# ---------------------------------------------------------------------------
# 2. get_swarm_status
# ---------------------------------------------------------------------------


def test_get_swarm_status_surfaces_live_progress(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.status = RunStatus.running
    store.create_run(run)
    TaskStore(store.run_dir(run.id)).save_task(
        run.tasks[0].model_copy(update={"status": TaskStatus.in_progress})
    )
    store.append_event(
        run.id,
        SwarmEvent(type="task_started", data={}, timestamp=_iso(datetime.now(timezone.utc))),
    )
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_swarm_status(run.id))

    assert payload["status"] == "running"
    assert payload["tasks"][0]["status"] == "in_progress"
    assert payload["is_stale"] is False


def test_get_swarm_status_surfaces_llm_request_metadata(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = "openai"
    run.model = "reasoning-model"
    run.reasoning_effort = "max"
    run.use_responses_api = True
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_swarm_status(run.id))

    assert payload["provider"] == "openai"
    assert payload["model"] == "reasoning-model"
    assert payload["reasoning_effort"] == "max"
    assert payload["use_responses_api"] is True


@pytest.mark.parametrize(
    "model",
    [
        "api_key=must-not-be-returned",
        "/private/socket",
        "gateway/v1",
        "private/api",
        "sk_credential_placeholder_51N4abcdefghijklm",
    ],
)
def test_get_swarm_status_redacts_non_public_llm_model_metadata(
    tmp_path,
    monkeypatch,
    model,
):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = "openai"
    run.model = model
    run.reasoning_effort = "max"
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_swarm_status(run.id))

    assert payload["provider"] == "openai"
    assert payload["model"] == "[redacted]"
    assert payload["reasoning_effort"] == "max"


def test_get_swarm_status_redacts_url_shaped_provider_metadata(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = "https://provider.example/path?session=private"
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_swarm_status(run.id))

    assert payload["provider"] == "[redacted]"


@pytest.mark.parametrize(
    "provider",
    [
        "private-gateway",
        "internal-gateway.invalid",
        "internal-gateway.invalid:8443",
        "internal-gateway.invalid/v1",
        "internal-gateway.invalid/v1?tenant=private",
        "127.0.0.1:8000",
        "127.0.0.1:8000/v1",
        "localhost:8000",
        "localhost:8000/v1",
    ],
)
def test_get_swarm_status_redacts_non_public_provider_metadata(tmp_path, monkeypatch, provider):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = provider
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_swarm_status(run.id))

    assert payload["provider"] == "[redacted]"


@pytest.mark.parametrize(
    "model",
    [
        "internal-gateway.invalid",
        "internal-gateway.invalid:8443",
        "internal-gateway.invalid/v1",
        "internal-gateway.invalid/v1?tenant=private",
        "127.0.0.1:8000/v1",
        "localhost:8000/v1",
        "/v1",
        "/private/socket",
        "gateway/v1",
        "private/api",
        "sk_credential_placeholder_51N4abcdefghijklm",
    ],
)
def test_list_runs_redacts_endpoint_like_model_metadata(tmp_path, monkeypatch, model):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = "openai"
    run.model = model
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.list_runs())

    assert payload[0]["model"] == "[redacted]"


def test_get_swarm_status_redacts_control_character_model_metadata(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.model = "model\x00must-not-be-returned"
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_swarm_status(run.id))

    assert payload["model"] == "[redacted]"


def test_list_runs_redacts_sensitive_llm_request_metadata(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = "openai"
    run.model = "api_key=must-not-be-returned"
    run.reasoning_effort = "max"
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.list_runs())

    assert payload[0]["provider"] == "openai"
    assert payload[0]["model"] == "[redacted]"
    assert payload[0]["reasoning_effort"] == "max"


def test_list_runs_surfaces_llm_request_metadata(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run()
    run.provider = "openai"
    run.model = "reasoning-model"
    run.reasoning_effort = "max"
    run.use_responses_api = False
    store.create_run(run)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.list_runs())

    assert payload[0]["provider"] == "openai"
    assert payload[0]["model"] == "reasoning-model"
    assert payload[0]["reasoning_effort"] == "max"
    assert payload[0]["use_responses_api"] is False


# ---------------------------------------------------------------------------
# 3. run_swarm async behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("wait_seconds,start_only", [(3600, False), (0, False), (3600, True)])
def test_mcp_alias_returns_the_desk_acknowledgment_without_waiting(monkeypatch, wait_seconds, start_only):
    """Legacy wait inputs never keep the MCP call open or poll the run."""
    def kickoff(playbook, *, as_of, budget, origin_session, identity_snapshot):
        assert playbook.definition_id == "builtin/investment_committee"
        assert "NVDA.US" in playbook.goal
        assert as_of is None and origin_session is None
        assert identity_snapshot is None
        return "r-desk"

    class Context:
        async def report_progress(self, *args, **kwargs):
            pytest.fail("The Desk alias must not poll or report synchronous progress")

    monkeypatch.setattr("src.desk.lead.start_desk_run", kickoff)
    payload = json.loads(asyncio.run(mcp_server.run_swarm(
        "investment_committee", {"target": "NVDA.US", "market": "US"},
        wait_seconds=wait_seconds, start_only=start_only, ctx=Context(),
    )))
    assert payload["run_id"] == "r-desk"
    assert payload["status"] == "pending"
    assert payload["panel_url"] == "/desk/runs/r-desk"
    assert payload["implementation"] == "lead"


# ---------------------------------------------------------------------------
# 4. reaper — per-run threshold + writes task files
# ---------------------------------------------------------------------------


def test_reaper_threshold_lifts_when_heartbeat_disabled(tmp_path, monkeypatch):
    """When the user disables heartbeats (interval set very high), the
    threshold must rise so a legitimately slow run isn't false-positive-
    reaped. Conversely the default 3s heartbeat keeps detection at 60s —
    silence past that means the host is genuinely dead."""
    # Disable heartbeat by setting a huge interval; threshold should clamp
    # to the retry ceiling (≤ 3660s for the long-timeout preset).
    monkeypatch.setenv("SWARM_HEARTBEAT_INTERVAL_S", "600")
    store = SwarmStore(base_dir=tmp_path)
    long_run = _base_run("r-long", timeout=1800, retries=1)
    long_run.status = RunStatus.running
    store.create_run(long_run)
    store.append_event(
        long_run.id,
        SwarmEvent(
            type="task_started",
            data={},
            timestamp=_iso(datetime.now(timezone.utc) - timedelta(minutes=40)),
        ),
    )

    threshold = store.compute_stale_threshold(long_run)
    assert threshold == 3660, f"expected retry_ceiling=3660 with heartbeat=600s, got {threshold}"

    # 40 min < 3660s threshold → must not be reaped.
    reaped = store.reap_stale_running_runs()
    assert reaped == []
    assert store.load_run(long_run.id).status == RunStatus.running


@pytest.mark.parametrize(
    ("kind", "has_lead", "should_reap"),
    [(None, False, True), ("desk", False, False), ("desk", True, True)],
    ids=["classic-swarm", "archived-desk", "lead-desk"],
)
def test_reaper_reaps_silent_run_and_writes_task_errors(tmp_path, kind, has_lead, should_reap):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run("r-orphan", timeout=60, retries=0)
    run.kind = kind
    run.status = RunStatus.running
    store.create_run(run)
    run_dir = store.run_dir(run.id)
    if has_lead:
        (run_dir / "lead.json").write_text('{"required":[]}', encoding="utf-8")
    TaskStore(store.run_dir(run.id)).save_task(
        run.tasks[0].model_copy(update={"status": TaskStatus.in_progress})
    )
    store.append_event(
        run.id,
        SwarmEvent(
            type="task_started",
            data={},
            timestamp=_iso(datetime.now(timezone.utc) - timedelta(hours=1)),
        ),
    )
    before = {path.relative_to(run_dir): path.read_bytes() for path in run_dir.rglob("*") if path.is_file()}

    reaped = store.reap_stale_running_runs()

    if not should_reap:
        assert reaped == []
        assert store.load_run(run.id).status == RunStatus.running
        assert {path.relative_to(run_dir): path.read_bytes() for path in run_dir.rglob("*") if path.is_file()} == before
        return

    assert reaped == ["r-orphan"]
    reloaded = store.load_run(run.id)
    assert reloaded.status == RunStatus.failed
    # Task file must reflect the failure so payloads are self-consistent.
    live_task = TaskStore(store.run_dir(run.id)).load_all()[0]
    assert live_task.status == TaskStatus.failed
    assert live_task.error and "reaped" in live_task.error.lower()
    assert live_task.completed_at is not None
    # run_reaped event emitted exactly once.
    assert sum(1 for e in store.read_events(run.id) if e.type == "run_reaped") == 1


def test_reaper_uses_recent_event_with_unicode_line_separators(tmp_path):
    store = SwarmStore(base_dir=tmp_path)
    now = datetime.now(timezone.utc)
    run = _base_run("r-unicode-heartbeat", timeout=60, retries=0)
    run.created_at = _iso(now - timedelta(hours=2))
    run.status = RunStatus.running
    store.create_run(run)
    TaskStore(store.run_dir(run.id)).save_task(run.tasks[0].model_copy(update={"status": TaskStatus.in_progress}))
    store.append_event(
        run.id,
        SwarmEvent(
            type="task_heartbeat",
            data={"note": "before\u2028after\u2029end"},
            timestamp=_iso(now),
        ),
    )

    assert store.reap_stale_running_runs() == []
    assert store.load_run(run.id).status == RunStatus.running
    assert store.read_events(run.id)[0].data["note"] == "before\u2028after\u2029end"


def test_reaper_leaves_terminal_tasks_alone(tmp_path):
    """If some tasks already completed before the host died, do not overwrite
    them — only the still-in-flight ones should turn failed."""
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run("r-mixed", timeout=60, retries=0)
    run.tasks.append(SwarmTask(id="t2", agent_id="analyst", prompt_template="do y"))
    run.status = RunStatus.running
    store.create_run(run)
    task_store = TaskStore(store.run_dir(run.id))
    task_store.save_task(run.tasks[0].model_copy(update={"status": TaskStatus.completed, "summary": "ok"}))
    task_store.save_task(run.tasks[1].model_copy(update={"status": TaskStatus.in_progress}))
    store.append_event(
        run.id,
        SwarmEvent(
            type="task_completed",
            data={},
            timestamp=_iso(datetime.now(timezone.utc) - timedelta(hours=1)),
        ),
    )

    store.reap_stale_running_runs()

    by_id = {t.id: t for t in task_store.load_all()}
    assert by_id["t1"].status == TaskStatus.completed
    assert by_id["t1"].summary == "ok"
    assert by_id["t2"].status == TaskStatus.failed


# ---------------------------------------------------------------------------
# 5. reap_stale_runs MCP tool
# ---------------------------------------------------------------------------


def test_reap_stale_runs_mcp_tool(tmp_path, monkeypatch):
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run("r-tool", timeout=30, retries=0)
    run.status = RunStatus.running
    store.create_run(run)
    store.append_event(
        run.id,
        SwarmEvent(
            type="task_started",
            data={},
            timestamp=_iso(datetime.now(timezone.utc) - timedelta(hours=1)),
        ),
    )
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.reap_stale_runs())

    assert payload == {"reaped": ["r-tool"]}
    assert store.load_run(run.id).status == RunStatus.failed
    assert TaskStore(store.run_dir(run.id)).load_task(run.tasks[0].id).status == TaskStatus.failed
    assert [event.type for event in store.read_events(run.id)] == ["task_started", "run_reaped"]


# ---------------------------------------------------------------------------
# 6. Layer-boundary snapshot keeps run.json fresh
# ---------------------------------------------------------------------------


def test_runtime_layer_boundary_sync_writes_run_json(tmp_path, monkeypatch):
    """After a layer finishes, run.json must show the layer's terminal task
    statuses without needing hydrate."""
    store = SwarmStore(base_dir=tmp_path)
    runtime = rt.SwarmRuntime(policy=ToolPolicy.from_config(get_env_config()), store=store, max_workers=1)
    run = _base_run("r-layer", timeout=5, retries=0)
    store.create_run(run)

    def fake_worker(*args, **kwargs):
        from src.swarm.models import WorkerResult
        return WorkerResult(status="completed", summary="ok")

    import threading

    monkeypatch.setattr(rt, "run_node", fake_worker)
    runtime._execute_run(run, threading.Event())

    # After _execute_run, run.json must reflect the completed task.
    reloaded = store.load_run(run.id)
    assert reloaded.tasks[0].status == TaskStatus.completed


# ---------------------------------------------------------------------------
# 7. Worker heartbeat
# ---------------------------------------------------------------------------


def test_worker_emits_task_heartbeat_during_tool_call():
    """A long-running tool call must emit task_heartbeat swarm events so the
    reaper has a precise liveness signal.

    Drives the same HeartbeatTimer wiring used in worker.py — proves the
    primitive ticks while a synthetic slow tool runs. The full worker pipeline
    needs an LLM + tool registry, which is out of scope for a unit test.
    """
    import time

    from src.kernel.progress import HeartbeatTimer

    captured: list[dict] = []
    with HeartbeatTimer(tool_name="slow_tool", interval=0.5, emit=captured.append):
        time.sleep(1.3)

    assert len(captured) >= 2
    assert all(p["tool"] == "slow_tool" for p in captured)


def test_reconcile_run_completes_a_silently_finished_run(tmp_path):
    """All tasks completed in tasks/*.json but run.json still ``running`` —
    a host crash between last layer sync and finalize. Reconcile must NOT
    declare the run failed; it must recover the real terminal status."""
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run("r-silent-done", timeout=60, retries=0)
    run.status = RunStatus.running
    store.create_run(run)
    TaskStore(store.run_dir(run.id)).save_task(
        run.tasks[0].model_copy(
            update={"status": TaskStatus.completed, "summary": "the answer is 42"}
        )
    )

    reconciled = store.reconcile_run(store.load_run(run.id), write=True)

    assert reconciled.status == RunStatus.completed
    assert reconciled.final_report == "the answer is 42"
    # Persisted: a second read shouldn't have to recompute.
    assert store.load_run(run.id).status == RunStatus.completed


def test_reconcile_run_does_not_overwrite_already_terminal(tmp_path):
    """Reconcile must be a no-op for runs that are already terminal —
    don't ever clobber a real completed/failed run."""
    store = SwarmStore(base_dir=tmp_path)
    run = _base_run("r-done", timeout=60, retries=0)
    run.status = RunStatus.completed
    run.final_report = "original report"
    store.create_run(run)
    TaskStore(store.run_dir(run.id)).save_task(
        run.tasks[0].model_copy(update={"status": TaskStatus.completed, "summary": "newer"})
    )

    reconciled = store.reconcile_run(store.load_run(run.id), write=True)

    assert reconciled.status == RunStatus.completed
    assert reconciled.final_report == "original report"


def test_compute_stale_threshold_obeys_heartbeat_floor(tmp_path, monkeypatch):
    """When SWARM_HEARTBEAT_INTERVAL_S is small (default 3s), threshold must
    be the heartbeat floor (60s), not the retry ceiling (3660s for a long-
    timeout preset). Earlier expression was algebraically equivalent to the
    ceiling and ignored heartbeat — defeated detection latency entirely."""
    monkeypatch.setenv("SWARM_HEARTBEAT_INTERVAL_S", "3.0")
    store = SwarmStore(base_dir=tmp_path)
    long_run = _base_run("r-long", timeout=1800, retries=1)  # retry_ceiling = 3660

    threshold = store.compute_stale_threshold(long_run)

    # heartbeat_floor = max(60, 30) = 60.
    # Correct math: max(60, min(60, 3660)) = 60.
    # Buggy math: min(3660, max(60, 3660)) = 3660.
    assert threshold == 60.0, f"expected 60s heartbeat floor, got {threshold}"


@pytest.mark.parametrize("tool_name", ["get_swarm_status", "get_run_result", "list_runs"])
@pytest.mark.parametrize(
    ("task_status", "expected_status"),
    [
        (TaskStatus.in_progress, "failed"),
        (TaskStatus.completed, "completed"),
        (None, "failed"),
    ],
    ids=["stale", "finished-tasks", "no-task-directory"],
)
def test_mcp_history_projects_terminal_status_without_writing(
    tmp_path, monkeypatch, tool_name, task_status, expected_status
):
    """Recover the visible status and preserve each file and directory."""
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    store = SwarmStore(base_dir=store_mod.swarm_runs_root())
    run = _base_run("r-zombie", timeout=60, retries=0)
    run.status = RunStatus.running
    run_dir = store.create_run(run)
    if task_status is None:
        (run_dir / "tasks").rmdir()
    else:
        TaskStore(run_dir).save_task(
            run.tasks[0].model_copy(
                update={"status": task_status, "summary": "Archived report"}
            )
        )
    store.append_event(
        run.id,
        SwarmEvent(
            type="task_started",
            data={},
            timestamp=_iso(datetime.now(timezone.utc) - timedelta(hours=1)),
        ),
    )
    before = _archive_snapshot(store.base_dir)

    tool = getattr(mcp_server, tool_name)
    if tool_name == "list_runs":
        [payload] = json.loads(tool())
        assert payload["task_counts"] == {"total": 1, expected_status: 1}
    else:
        payload = json.loads(tool(run.id))
        assert payload["tasks"][0]["status"] == expected_status
        if expected_status == "completed":
            assert payload["final_report"] == "Archived report"
        if tool_name == "get_run_result":
            assert payload["ready"] is True

    assert payload["run_id"] == run.id
    assert payload["status"] == expected_status
    assert _archive_snapshot(store.base_dir) == before


def _archive_snapshot(root: Path) -> dict[Path, tuple[int, bytes | None]]:
    """Capture directory entries, file bytes, and their modification times."""
    return {
        path.relative_to(root): (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
        for path in (root, *root.rglob("*"))
    }


@pytest.mark.parametrize("tool_name", ["get_swarm_status", "get_run_result", "list_runs"])
def test_mcp_history_does_not_create_missing_storage(tmp_path, monkeypatch, tool_name):
    """Preserve a missing runtime root and the normal empty-store response."""
    runtime_root = tmp_path / "runtime"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(runtime_root))
    tool = getattr(mcp_server, tool_name)
    if tool_name == "list_runs":
        assert json.loads(tool()) == []
    else:
        assert json.loads(tool("missing")) == {"status": "error", "error": "Run missing not found"}
    assert not runtime_root.exists()


def test_mcp_run_result_rejects_path_shaped_run_id_without_outside_write(tmp_path, monkeypatch):
    """MCP result lookups must not treat run_id as a filesystem path.

    The MCP status tools reject traversal-shaped run IDs just like HTTP routes.
    """
    base_dir = tmp_path / "runs"
    outside_dir = tmp_path / "outside" / "victim"
    base_dir.mkdir()
    outside_dir.mkdir(parents=True)
    traversal_id = os.path.relpath(outside_dir, base_dir)
    store = SwarmStore(base_dir=base_dir)
    run = _base_run(traversal_id)
    run.status = RunStatus.running
    run.tasks[0] = run.tasks[0].model_copy(
        update={"status": TaskStatus.completed, "summary": "SAFE_MCP_SWARM_MARKER"}
    )
    (outside_dir / "run.json").write_text(run.model_dump_json(indent=2), encoding="utf-8")
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: store.base_dir)

    payload = json.loads(mcp_server.get_run_result(traversal_id))

    assert payload["status"] == "error"
    assert "run_id" in payload["error"]
    assert not (outside_dir / "tasks").exists()
    assert not (outside_dir / "events.jsonl").exists()


def test_worker_source_wires_heartbeat_around_llm_streaming():
    """LLM call must also be wrapped — slow first-token / reasoning-mode /
    pure-tool-call responses can go 30s+ without text chunks. Earlier
    versions only wrapped registry.execute, leaving a real loophole where
    reconcile_run would mark a healthy run failed mid-LLM-call."""
    import inspect
    import re
    source = inspect.getsource(worker_mod)
    timer_match = re.search(
        r'with HeartbeatTimer\(\s*tool_name=f"llm:', source
    )
    timer_idx = timer_match.start() if timer_match else -1
    stream_idx = source.find("llm.stream_chat(", timer_idx)
    assert 0 < timer_idx < stream_idx, (
        "llm.stream_chat must be wrapped in a HeartbeatTimer so the stale-"
        "run reaper can't false-positive a slow LLM call."
    )


def test_heartbeat_interval_env_var_is_robust_to_garbage(monkeypatch):
    """A bad SWARM_HEARTBEAT_INTERVAL_S value must NOT crash worker import.
    Previously a typo (``"abc"``) raised ValueError at module top-level and
    took down every swarm path. Falls back to 3.0s now."""
    monkeypatch.setenv("SWARM_HEARTBEAT_INTERVAL_S", "abc")

    assert get_env_config().swarm.swarm_heartbeat_interval_s == 3.0


def test_worker_source_wires_heartbeat_around_tool_execute():
    """The common tool wait wraps registry dispatch in its heartbeat."""
    import inspect
    from src.kernel.tool_runner import wait_for_tool
    from src.product.tool_invocation import ToolInvocation

    invocation = inspect.getsource(ToolInvocation._invoke_tool)
    assert "HeartbeatTimer(" in invocation
    assert "heartbeat=heartbeat" in invocation
    assert "registry.execute(tool_name, effective_args)" in invocation
    wait = inspect.getsource(wait_for_tool)
    assert "with heartbeat(_on_heartbeat)" in wait
    assert "result_queue.get(timeout=wait)" in wait
