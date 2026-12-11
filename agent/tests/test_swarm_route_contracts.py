"""Public swarm REST and SSE contract regressions."""

from __future__ import annotations

from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api_server
import src.api.swarm_routes as swarm_routes
from src.swarm.models import RunStatus, SwarmEvent, SwarmRun, SwarmTask, TaskStatus
from src.swarm.store import SwarmStore
from src.swarm.task_store import TaskStore


@pytest.fixture
def swarm_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SwarmStore:
    """Route the process-wide swarm endpoint at an isolated on-disk store."""
    store = SwarmStore(base_dir=tmp_path / "runs")
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setattr(api_server, "_API_KEY", "")
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", SimpleNamespace(_store=store))
    return store


def _client() -> TestClient:
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def _create_run(
    store: SwarmStore,
    *,
    run_id: str = "run-contract",
    status: RunStatus = RunStatus.pending,
    tasks: list[SwarmTask] | None = None,
) -> SwarmRun:
    run = SwarmRun(
        id=run_id,
        preset_name="contract-test",
        status=status,
        created_at="2026-07-16T00:00:00+00:00",
        completed_at=(
            "2026-07-16T00:00:01+00:00" if status == RunStatus.completed else None
        ),
        tasks=tasks or [],
    )
    store.create_run(run)
    return run


@pytest.fixture
def archived_runs(swarm_store: SwarmStore) -> SwarmStore:
    """Seed classic archives with stale, silently finished, and saved terminal states.

    Args:
        swarm_store: Isolated store served by the test API.

    Returns:
        The populated archive store.
    """
    for run_id, run_status, task_status in (
        ("old-stale", RunStatus.running, TaskStatus.in_progress),
        ("old-silent-completion", RunStatus.running, TaskStatus.completed),
        ("old-completed", RunStatus.completed, TaskStatus.completed),
    ):
        task = SwarmTask(id="task-1", agent_id="analyst", prompt_template="Research")
        run = _create_run(swarm_store, run_id=run_id, status=run_status, tasks=[task])
        run_dir = swarm_store.run_dir(run.id)
        TaskStore(run_dir).save_task(
            task.model_copy(update={"status": task_status, "summary": f"Report for {run_id}"})
        )
        (run_dir / "artifacts" / "notes.txt").write_text("Archived notes", encoding="utf-8")
        swarm_store.append_event(
            run.id, SwarmEvent(type="archived_event", timestamp=run.created_at)
        )
    return swarm_store


def _file_snapshot(root: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def test_swarm_list_projects_archives_without_writing(archived_runs: SwarmStore) -> None:
    """The archive index shows projected terminal status without persisting recovery."""
    before = _file_snapshot(archived_runs.base_dir)

    response = _client().get("/swarm/runs")

    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()}
    assert {run_id: row["status"] for run_id, row in rows.items()} == {
        "old-stale": "failed",
        "old-silent-completion": "completed",
        "old-completed": "completed",
    }
    assert rows["old-stale"]["completed_count"] == 0
    assert rows["old-silent-completion"]["completed_count"] == 1
    assert rows["old-completed"]["completed_count"] == 1
    assert all(row["task_count"] == 1 and not row["is_stale"] for row in rows.values())
    assert _file_snapshot(archived_runs.base_dir) == before


@pytest.mark.parametrize(
    ("run_id", "status"),
    (("old-stale", "failed"), ("old-silent-completion", "completed"), ("old-completed", "completed")),
)
def test_swarm_detail_projects_archives_without_writing(
    archived_runs: SwarmStore, run_id: str, status: str
) -> None:
    """The archive detail projects task state and report from saved records."""
    before = _file_snapshot(archived_runs.base_dir)

    response = _client().get(f"/swarm/runs/{run_id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == status
    assert payload["is_stale"] is False
    assert payload["completed_at"] is not None
    assert _client().get(f"/swarm/runs/{run_id}").json()["completed_at"] == payload["completed_at"]
    assert payload["tasks"][0]["status"] == status
    assert payload["report_is_partial"] is (status == "failed")
    if status == "failed":
        assert "host process likely exited" in payload["tasks"][0]["error"]
        assert payload["final_report"] == f"## analyst (failed)\n\nReport for {run_id}"
    else:
        assert payload["final_report"] == f"Report for {run_id}"
    assert _file_snapshot(archived_runs.base_dir) == before


def test_swarm_events_finishes_stale_archive_without_writing(archived_runs: SwarmStore) -> None:
    """SSE replays the archive and closes with the projected terminal status."""
    before = _file_snapshot(archived_runs.base_dir)

    response = _client().get("/swarm/runs/old-stale/events")

    assert response.status_code == 200
    assert "id: 1\nevent: archived_event" in response.text
    assert "id: 2\nevent: run_reaped" in response.text
    assert response.text.endswith('event: done\ndata: {"status": "failed"}\n\n')
    after_first = _client().get("/swarm/runs/old-stale/events", headers={"Last-Event-ID": "1"})
    after_reap = _client().get("/swarm/runs/old-stale/events", headers={"Last-Event-ID": "2"})
    assert "id: 2\nevent: run_reaped" in after_first.text
    assert after_reap.text == 'event: done\ndata: {"status": "failed"}\n\n'
    assert _file_snapshot(archived_runs.base_dir) == before


def test_swarm_events_returns_404_before_streaming_missing_run(
    swarm_store: SwarmStore,
) -> None:
    response = _client().get("/swarm/runs/missing-run/events")

    assert response.status_code == 404
    assert response.json()["detail"] == "Run missing-run not found"


def test_swarm_events_resumes_from_last_event_id_header(
    swarm_store: SwarmStore,
) -> None:
    run = _create_run(swarm_store, status=RunStatus.completed)
    for index in range(1, 4):
        swarm_store.append_event(
            run.id,
            SwarmEvent(
                type=f"step_{index}",
                data={"index": index},
                timestamp=f"2026-07-16T00:00:0{index}+00:00",
            ),
        )

    response = _client().get(
        f"/swarm/runs/{run.id}/events?last_index=1",
        headers={"Last-Event-ID": "2"},
    )

    assert response.status_code == 200
    assert "event: step_1" not in response.text
    assert "event: step_2" not in response.text
    assert "id: 3\nevent: step_3" in response.text
    assert 'event: done\ndata: {"status": "completed"}' in response.text


def test_swarm_events_keeps_last_index_query_compatibility(
    swarm_store: SwarmStore,
) -> None:
    run = _create_run(swarm_store, status=RunStatus.completed)
    for index in range(1, 3):
        swarm_store.append_event(
            run.id,
            SwarmEvent(
                type=f"query_step_{index}",
                timestamp=f"2026-07-16T00:00:0{index}+00:00",
            ),
        )

    response = _client().get(f"/swarm/runs/{run.id}/events?last_index=1")

    assert response.status_code == 200
    assert "event: query_step_1" not in response.text
    assert "id: 2\nevent: query_step_2" in response.text


def test_swarm_detail_uses_redacted_public_task_projection(
    swarm_store: SwarmStore,
) -> None:
    internal_path = str(
        Path.cwd() / "agent" / ".swarm" / "runs" / "secret" / "task.log"
    )
    _create_run(
        swarm_store,
        tasks=[
            SwarmTask(
                id="task-1",
                agent_id="analyst",
                prompt_template="internal prompt",
                summary="Public summary",
                artifacts=[internal_path],
                error=f"failed while reading {internal_path}",
                worker_iterations=3,
            )
        ],
    )

    response = _client().get("/swarm/runs/run-contract")

    assert response.status_code == 200
    task = response.json()["tasks"][0]
    assert task["summary"] == "Public summary"
    assert "<redacted>" in task["error"]
    assert internal_path not in response.text
    assert "artifacts" not in task
    assert "prompt_template" not in task
    assert task["worker_iterations"] == 3
    assert task["iterations"] == 3


@pytest.mark.parametrize("surface", ["rest", "cli"])
def test_retry_stale_archive_leaves_original_bytes_untouched(archived_runs, monkeypatch, surface):
    from cli.commands import swarm_runtime
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.swarm.runtime import SwarmRuntime

    old = archived_runs.load_run("old-stale")
    old.preset_name = "research"
    old.user_vars = {"data_request": "data", "analysis_request": "analysis", "report_request": "report"}
    archived_runs.update_run(old)
    original = archived_runs.run_dir(old.id)
    before = _file_snapshot(original)
    runtime = SwarmRuntime(store=archived_runs, policy=ToolPolicy.from_config(get_env_config()))
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", runtime)
    finished = Event()

    def execute(self, run, *_args, **_kwargs):
        run.status = RunStatus.completed
        self._store.update_run(run)
        finished.set()

    monkeypatch.setattr(SwarmRuntime, "_execute_run", execute)
    if surface == "rest":
        client = _client()
        resume = client.post(f"/swarm/runs/{old.id}/retry?resume=true")
        assert resume.status_code == 400
        assert "Start a new run explicitly" in resume.text
        assert _file_snapshot(original) == before
        fresh = client.post(f"/swarm/runs/{old.id}/retry")
        assert fresh.status_code == 200, fresh.text
        assert fresh.json()["id"] != old.id
    else:
        monkeypatch.setattr(swarm_runtime.common, "SWARM_DIR", archived_runs.base_dir)
        monkeypatch.setattr(swarm_runtime, "_watch_swarm_run", lambda *args: 0)
        assert swarm_runtime.cmd_swarm_retry_live(old.id, resume=True) == 2
        assert _file_snapshot(original) == before
        assert swarm_runtime.cmd_swarm_retry_live(old.id) == 0
    assert finished.wait(4)
    assert _file_snapshot(original) == before
