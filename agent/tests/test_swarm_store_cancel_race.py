"""Exercise the two orderings of cancellation and terminal snapshot commits."""

from __future__ import annotations

import errno
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest

import src.swarm.store as store_mod
from src.swarm.models import RunStatus, SwarmRun
from src.swarm.store import SwarmStore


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
