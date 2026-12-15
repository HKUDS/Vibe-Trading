"""Exercise the two orderings of cancellation and terminal snapshot commits."""

from __future__ import annotations

import errno
import json
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest

import src.run_store.store as store_mod
from src.run_store.models import RunStatus, SwarmRun
from src.run_store.store import SwarmStore


def _assert_lock_is_held(path):
    """Probe a different file handle without waiting for the paused writer."""
    with path.open("a+b") as handle:
        with pytest.raises(OSError) as blocked:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert blocked.value.errno in {errno.EACCES, errno.EAGAIN}


@pytest.mark.parametrize("kind", [None, "desk"], ids=["classic", "desk"])
@pytest.mark.parametrize("terminal_status", [RunStatus.completed, RunStatus.failed])
@pytest.mark.parametrize("cancel_first", [False, True], ids=["terminal-first", "cancel-first"])
def test_cancel_and_terminal_commit_share_the_state_lock(tmp_path, monkeypatch, kind, terminal_status, cancel_first):
    """Pause the first writer before publication and start the other operation."""
    cancelling = SwarmStore(tmp_path)
    committing = SwarmStore(tmp_path)
    running = SwarmRun(
        id="race", preset_name="demo", kind=kind, status=RunStatus.running,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    run_dir = committing.create_run(running)
    marker = run_dir / store_mod.CANCEL_REQUESTED_FILENAME
    terminal = running.model_copy(update={
        "status": terminal_status, "final_report": "already generated",
        "report_is_partial": terminal_status is RunStatus.failed,
    })

    ready = threading.Barrier(2)
    release = threading.Event()

    def pause():
        ready.wait(timeout=5)
        assert release.wait(timeout=5), "the test did not release the paused writer"

    if cancel_first:
        real_open = Path.open

        def pause_before_marker(path, mode="r", *args, **kwargs):
            if path == marker and mode == "x":
                pause()
            return real_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", pause_before_marker)
        leader, follower = cancelling.request_cancel, committing.update_run
        leader_arg, follower_arg = running.id, terminal
    else:
        real_atomic_write = committing._atomic_write

        def pause_before_replace(path, payload):
            pause()
            real_atomic_write(path, payload)

        monkeypatch.setattr(committing, "_atomic_write", pause_before_replace)
        leader, follower = committing.update_run, cancelling.request_cancel
        leader_arg, follower_arg = terminal, running.id

    real_lock = store_mod._lock_run_state
    test_thread = threading.current_thread()

    @contextmanager
    def release_on_lock_attempt(directory):
        if threading.current_thread() is test_thread:
            _assert_lock_is_held(directory / store_mod._RUN_STATE_LOCK_FILENAME)
            release.set()
        with real_lock(directory):
            yield

    monkeypatch.setattr(store_mod, "_lock_run_state", release_on_lock_attempt)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(leader, leader_arg)
        try:
            ready.wait(timeout=5)
            second_result = follower(follower_arg)
        finally:
            release.set()
        first_result = first.result(timeout=5)

    expected = RunStatus.cancelled if cancel_first else terminal_status
    accepted = first_result if cancel_first else second_result
    persisted = committing.load_run(running.id)
    assert accepted is cancel_first
    assert marker.is_file() is cancel_first
    assert persisted.status is terminal.status is expected
    assert persisted.report_is_partial is terminal.report_is_partial is (expected is not RunStatus.completed)
    assert persisted.final_report == "already generated"


def _running():
    return SwarmRun(
        id="race", preset_name="demo", kind="desk", status=RunStatus.running,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX symlink and FIFO semantics")
@pytest.mark.parametrize("lock_type", ["dangling-link", "fifo", "directory"])
def test_invalid_lock_never_creates_a_marker_or_replaces_the_snapshot(tmp_path, lock_type):
    store = SwarmStore(tmp_path)
    run = _running()
    run_dir = store.create_run(run)
    path = run_dir / store_mod._RUN_STATE_LOCK_FILENAME
    target = tmp_path / "outside"
    if lock_type == "dangling-link":
        path.symlink_to(target)
    elif lock_type == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    before = (run_dir / "run.json").read_bytes()

    with pytest.raises(ValueError, match="Could not acquire swarm run state lock"):
        store.request_cancel(run.id)
    with pytest.raises(ValueError, match="Could not acquire swarm run state lock"):
        store.update_run(run.model_copy(update={"status": RunStatus.completed}))
    assert not target.exists()
    assert not (run_dir / store_mod.CANCEL_REQUESTED_FILENAME).exists()
    assert (run_dir / "run.json").read_bytes() == before


def test_windows_lock_attribute_check_rejects_reparse_points():
    for directory in (True, False):
        ordinary = stat.FILE_ATTRIBUTE_DIRECTORY if directory else stat.FILE_ATTRIBUTE_NORMAL
        store_mod._check_windows_lock_attributes(ordinary, directory=directory)
        with pytest.raises(OSError, match="Invalid run state lock path"):
            store_mod._check_windows_lock_attributes(
                ordinary | stat.FILE_ATTRIBUTE_REPARSE_POINT, directory=directory,
            )


@pytest.mark.skipif(os.name == "nt", reason="injects a POSIX flock failure")
def test_lock_failure_returns_an_explicit_cancel_error_and_leaves_state_retryable(tmp_path, monkeypatch):
    import fcntl

    store = SwarmStore(tmp_path)
    run = _running()
    store.create_run(run)
    terminal = run.model_copy(update={"status": RunStatus.completed})

    def refuse(*_args):
        raise OSError(errno.EAGAIN, "lock unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "flock", refuse)
        patch.setattr(store_mod, "_RUN_STATE_LOCK_TIMEOUT_SECONDS", 0.05)
        with pytest.raises(ValueError, match="Could not acquire swarm run state lock"):
            store.request_cancel(run.id)
        with pytest.raises(ValueError, match="Could not acquire swarm run state lock"):
            store.update_run(terminal)
        assert not store.cancel_requested(run.id)
        assert store.load_run(run.id) == run
    assert store.request_cancel(run.id)
    store.update_run(terminal)
    assert store.load_run(run.id).status is RunStatus.cancelled


@pytest.mark.parametrize("operation", ["cancel", "update", "reconcile"])
def test_finalize_refuses_same_thread_state_lock_reentry(tmp_path, monkeypatch, operation):
    owner = SwarmStore(tmp_path)
    other = SwarmStore(tmp_path)
    running = _running()
    owner.create_run(running)
    terminal = running.model_copy(update={"status": RunStatus.completed})
    monkeypatch.setattr(store_mod, "_RUN_STATE_LOCK_TIMEOUT_SECONDS", 0.05)

    def finalize(_snapshot):
        # A callback may still read the preceding committed snapshot.
        assert other.load_run(running.id) == running
        if operation == "cancel":
            other.request_cancel(running.id)
        elif operation == "update":
            other.update_run(terminal)
        else:
            other.reconcile_run(running, write=True)

    with pytest.raises(ValueError, match="re-enter.*same thread"):
        owner.update_run(terminal, finalize=finalize)
    assert owner.load_run(running.id) == running
    assert not owner.cancel_requested(running.id)
    owner.update_run(terminal)
    assert owner.load_run(running.id) == terminal


def test_contended_state_lock_times_out_then_allows_retry(tmp_path, monkeypatch, capsys):
    import mcp_server
    from cli.commands import swarm_runtime

    owner = SwarmStore(tmp_path)
    other = SwarmStore(tmp_path)
    running = _running()
    run_dir = owner.create_run(running)
    (run_dir / "lead.json").write_text("{}")
    terminal = running.model_copy(update={"status": RunStatus.completed})
    monkeypatch.setattr(store_mod, "_RUN_STATE_LOCK_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(store_mod, "swarm_runs_root", lambda: tmp_path)
    monkeypatch.setattr(swarm_runtime.common, "SWARM_DIR", tmp_path)

    with ThreadPoolExecutor(max_workers=4) as pool:
        with store_mod._lock_run_state(run_dir):
            cancel = pool.submit(other.request_cancel, running.id)
            commit = pool.submit(other.update_run, terminal)
            mcp_cancel = pool.submit(mcp_server.desk_runs, "cancel", running.id)
            cli_cancel = pool.submit(swarm_runtime.cmd_swarm_cancel, running.id)
            for attempt in (cancel, commit):
                with pytest.raises(ValueError, match="timed out; retry"):
                    attempt.result(timeout=2)
            reply = json.loads(mcp_cancel.result(timeout=2))
            assert reply["status"] == "error" and "timed out; retry" in reply["error"]
            assert cli_cancel.result(timeout=2) == 1
            assert "timed out; retry" in capsys.readouterr().out
            assert owner.load_run(running.id) == running
            assert not owner.cancel_requested(running.id)
    assert other.request_cancel(running.id)
    owner.update_run(terminal)
    assert owner.load_run(running.id).status is RunStatus.cancelled


def test_terminal_snapshot_is_monotonic_and_accepts_late_usage(tmp_path):
    owner = SwarmStore(tmp_path)
    other = SwarmStore(tmp_path)
    running = _running()
    owner.create_run(running)
    terminal = running.model_copy(update={
        "status": RunStatus.completed, "completed_at": "2026-12-11T00:00:00Z",
        "final_report": "committed report", "total_input_tokens": 30,
    })
    pending = running.model_copy(update={"status": RunStatus.pending})
    other.update_run(pending)
    assert owner.load_run(running.id) == running

    owner.update_run(terminal)
    stale_terminal = running.model_copy(update={"status": RunStatus.failed, "final_report": "stale report"})
    for stale in (running, stale_terminal):
        other.update_run(stale)
        assert owner.load_run(terminal.id) == terminal
        assert stale.status is RunStatus.completed
        assert other.request_cancel(terminal.id) is False

    late = terminal.model_copy(update={"total_input_tokens": 50})
    other.update_run(late)
    owner.update_run(terminal)
    assert owner.load_run(terminal.id) == late


@pytest.mark.parametrize("commit_terminal", [False, True])
def test_recovery_checks_the_committed_snapshot_before_writing_tasks(tmp_path, monkeypatch, commit_terminal):
    from src.run_store.models import SwarmTask, TaskStatus

    store = SwarmStore(tmp_path)
    run = _running().model_copy(update={
        "kind": None, "created_at": "2000-01-01T00:00:00Z",
        "tasks": [SwarmTask(id="t1", agent_id="a", prompt_template="report")],
    })
    run_dir = store.create_run(run)
    committed = run.model_copy(update={"total_input_tokens": 5})
    if commit_terminal:
        committed.status = RunStatus.completed
        committed.final_report = "owner finished first"
    project = store.project_run

    def race(source):
        result = project(source)
        if source == run:
            assert result[1].type == "run_reaped"
            SwarmStore(tmp_path).update_run(committed)
        return result

    monkeypatch.setattr(store, "project_run", race)
    assert store.reconcile_run(run) == committed
    assert store.load_run(run.id) == committed
    assert not list((run_dir / "tasks").iterdir())
    assert store.read_events(run.id) == []
    assert committed.tasks[0].status is TaskStatus.pending
