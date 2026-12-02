"""CLI /fork and /compact must not reconcile a live server's turns as interrupted.

Constructing a session service marks every pending or running turn on disk as
interrupted, which is valid only for the directory's single live owner. A
running ``vibe-trading serve`` holds that ownership through the sessions lock,
so a one-shot CLI command has to claim it too and be refused while it is held.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from cli.commands import chat, common, session
from src.session.models import Attempt, Session
from src.session.runtime_lock import claim_sessions_dir, release_sessions_dir
from src.session.store import SessionStore

AGENT_DIR = Path(__file__).resolve().parents[1]
# `cli` re-exports its `main` function, which shadows the module of that name.
cli_main = importlib.import_module("cli.main")


def _running_attempt(store: SessionStore) -> tuple[str, str]:
    created = store.create_session(Session(title="served"))
    attempt = Attempt(session_id=created.session_id, prompt="long task")
    attempt.mark_running()
    store.create_attempt(attempt)
    return created.session_id, attempt.attempt_id


@pytest.fixture
def server_holding(tmp_path):
    """Hold the sessions lock from another process, as `vibe-trading serve` does."""
    sessions = tmp_path / "sessions"
    store = SessionStore(base_dir=sessions)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time; sys.path.insert(0, sys.argv[1]);"
            "from src.session.runtime_lock import claim_sessions_dir;"
            "claim_sessions_dir(sys.argv[2], 'the HTTP server'); print('held', flush=True);"
            "time.sleep(60)",
            str(AGENT_DIR),
            str(sessions),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        yield store
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.parametrize("command", ["fork", "compact"])
def test_a_session_command_is_refused_while_the_server_owns_the_directory(
    server_holding, monkeypatch, command
):
    store = server_holding
    session_id, attempt_id = _running_attempt(store)
    monkeypatch.setattr(cli_main, "_session_store", lambda: store)
    ctx = SimpleNamespace(session_id=session_id)

    if command == "fork":
        code = session.cmd_fork(ctx, "turn-1")
    else:
        code = chat.cmd_compact(ctx, "keep the decisions")

    assert code == 1
    assert store.get_attempt(session_id, attempt_id).status.value == "running"


def test_the_service_runs_and_releases_the_directory_when_it_is_free(tmp_path):
    store = SessionStore(base_dir=tmp_path / "sessions")

    result = common.run_with_session_service(store, lambda service: type(service).__name__)

    assert result == "SessionService"
    # Released: another owner can claim the directory afterwards.
    claim_sessions_dir(store.base_dir, "the HTTP server")
    release_sessions_dir(store.base_dir, "the HTTP server")


def test_the_directory_is_released_when_the_operation_fails(tmp_path):
    store = SessionStore(base_dir=tmp_path / "sessions")

    def fail(_service):
        raise ValueError("refused")

    with pytest.raises(ValueError, match="refused"):
        common.run_with_session_service(store, fail)

    claim_sessions_dir(store.base_dir, "the HTTP server")
    release_sessions_dir(store.base_dir, "the HTTP server")
