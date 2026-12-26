"""Regression tests for local path validation in connector revoke and CLI/session lookups."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import cli.commands.common as cmd_common
import cli.commands.execution as cmd_execution
import cli.commands.inspection as cmd_inspection
import cli.commands.live as cmd_live
import src.live.paths as live_paths
from src.session.models import Attempt, Session
from src.session.store import SessionStore


TRAVERSAL_IDS = [
    "",
    ".",
    "..",
    "../secret",
    "..\\secret",
    "a/b",
    "a\\b",
    "foo/../bar",
    "/etc/passwd",
    "bad\x00id",
    "a" * 129,
]


@pytest.fixture()
def live_root(tmp_path: Path):
    """Redirect live-channel runtime root to a temporary directory."""
    with patch.object(live_paths, "get_runtime_root", return_value=tmp_path):
        yield tmp_path


class TestLiveRevokePathConfinement:
    def test_refuses_out_of_tree_cache_dir(self, live_root: Path) -> None:
        outside = live_root / "outside_cache"
        outside.mkdir(parents=True)
        sentinel = outside / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")
        broker_dir = live_root / "live" / "robinhood"
        broker_dir.mkdir(parents=True)
        mandate = broker_dir / "mandate.json"
        mandate.write_text("{}", encoding="utf-8")

        fake_cfg = SimpleNamespace(auth=SimpleNamespace(cache_dir=str(outside)))
        with patch("cli.commands.live._live_server_config", return_value=fake_cfg):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert sentinel.exists()
        assert mandate.exists()

    def test_refuses_broker_dir_itself_as_cache_dir(self, live_root: Path) -> None:
        broker_dir = live_root / "live" / "robinhood"
        broker_dir.mkdir(parents=True)
        halt_file = broker_dir / "HALT"
        halt_file.write_text("halted", encoding="utf-8")
        mandate = broker_dir / "mandate.json"
        mandate.write_text("{}", encoding="utf-8")

        fake_cfg = SimpleNamespace(auth=SimpleNamespace(cache_dir=str(broker_dir)))
        with patch("cli.commands.live._live_server_config", return_value=fake_cfg):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert halt_file.exists()
        assert mandate.exists()

    def test_refuses_symlinked_cache_dir_to_outside(self, live_root: Path) -> None:
        outside = live_root / "outside_target"
        outside.mkdir(parents=True)
        sentinel = outside / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")

        broker_dir = live_root / "live" / "robinhood"
        broker_dir.mkdir(parents=True)
        oauth_link = broker_dir / "oauth"
        oauth_link.symlink_to(outside)

        fake_cfg = SimpleNamespace(auth=SimpleNamespace(cache_dir=str(oauth_link)))
        with patch("cli.commands.live._live_server_config", return_value=fake_cfg):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert oauth_link.is_symlink()
        assert sentinel.exists()

    def test_refuses_default_oauth_symlink_without_config(self, live_root: Path) -> None:
        outside = live_root / "outside_target"
        outside.mkdir(parents=True)
        sentinel = outside / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")

        broker_dir = live_root / "live" / "robinhood"
        broker_dir.mkdir(parents=True)
        (broker_dir / "oauth").symlink_to(outside)

        with patch("cli.commands.live._live_server_config", return_value=None):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert sentinel.exists()

    def test_refuses_dangling_symlink_cache_dir(self, live_root: Path) -> None:
        broker_dir = live_root / "live" / "robinhood"
        broker_dir.mkdir(parents=True)
        dangling = broker_dir / "oauth"
        dangling.symlink_to(live_root / "does_not_exist")

        fake_cfg = SimpleNamespace(auth=SimpleNamespace(cache_dir=str(dangling)))
        with patch("cli.commands.live._live_server_config", return_value=fake_cfg):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert dangling.is_symlink()

    def test_refuses_symlinked_intermediate_parent(self, live_root: Path) -> None:
        outside = live_root / "outside_parent"
        (outside / "oauth").mkdir(parents=True)
        sentinel = outside / "oauth" / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")

        broker_dir = live_root / "live" / "robinhood"
        broker_dir.mkdir(parents=True)
        (broker_dir / "link").symlink_to(outside)

        nested = broker_dir / "link" / "oauth"
        fake_cfg = SimpleNamespace(auth=SimpleNamespace(cache_dir=str(nested)))
        with patch("cli.commands.live._live_server_config", return_value=fake_cfg):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert sentinel.exists()

    def test_refuses_symlinked_broker_dir(self, live_root: Path) -> None:
        outside = live_root / "outside_broker"
        outside.mkdir(parents=True)
        mandate = outside / "mandate.json"
        mandate.write_text("{}", encoding="utf-8")

        live_dir = live_root / "live"
        live_dir.mkdir(parents=True)
        (live_dir / "robinhood").symlink_to(outside)

        with patch("cli.commands.live._live_server_config", return_value=None):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_RUN_FAILED
        assert mandate.exists()

    def test_allows_valid_subdir_cache_dir(self, live_root: Path) -> None:
        broker_dir = live_root / "live" / "robinhood"
        custom_oauth = broker_dir / "custom_oauth"
        custom_oauth.mkdir(parents=True)
        (custom_oauth / "token.json").write_text("{}", encoding="utf-8")
        mandate = broker_dir / "mandate.json"
        mandate.write_text("{}", encoding="utf-8")

        fake_cfg = SimpleNamespace(auth=SimpleNamespace(cache_dir=str(custom_oauth)))
        with patch("cli.commands.live._live_server_config", return_value=fake_cfg):
            rc = cmd_live.cmd_live_revoke("robinhood")

        assert rc == cmd_common.EXIT_SUCCESS
        assert not custom_oauth.exists()
        assert not mandate.exists()


class TestCliRunIdValidation:
    @pytest.mark.parametrize("bad_id", TRAVERSAL_IDS)
    def test_cmd_continue_rejects_invalid_run_id(self, tmp_path: Path, monkeypatch, capsys, bad_id: str) -> None:
        monkeypatch.setattr(cmd_common, "RUNS_DIR", tmp_path / "runs")
        monkeypatch.setattr(cmd_common, "SESSIONS_DIR", tmp_path / "sessions")
        (tmp_path / "secret").mkdir(exist_ok=True)

        rc = cmd_execution.cmd_continue(bad_id, "follow up", 1, no_rich=True)
        assert rc == cmd_common.EXIT_USAGE_ERROR
        assert "Invalid run ID." in capsys.readouterr().out

    def test_cmd_continue_rejects_traversal_to_existing_sibling(self, tmp_path: Path, monkeypatch) -> None:
        runs_dir = tmp_path / "runs"
        runs_dir.mkdir()
        (tmp_path / "secret").mkdir()
        monkeypatch.setattr(cmd_common, "RUNS_DIR", runs_dir)
        monkeypatch.setattr(cmd_common, "SESSIONS_DIR", tmp_path / "sessions")

        called = False

        def fake_execute(*args, **kwargs):
            nonlocal called
            called = True
            return {"status": "success"}

        monkeypatch.setattr(cmd_execution, "_execute_prompt", fake_execute)
        rc = cmd_execution.cmd_continue("../secret", "follow up", 1, no_rich=True)
        assert rc == cmd_common.EXIT_USAGE_ERROR
        assert called is False

    def test_cmd_continue_rejects_symlinked_run_dir(self, tmp_path: Path, monkeypatch) -> None:
        runs_dir = tmp_path / "runs"
        runs_dir.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (runs_dir / "linked-run").symlink_to(outside)
        monkeypatch.setattr(cmd_common, "RUNS_DIR", runs_dir)
        monkeypatch.setattr(cmd_common, "SESSIONS_DIR", tmp_path / "sessions")

        rc = cmd_execution.cmd_continue("linked-run", "follow up", 1, no_rich=True)
        assert rc == cmd_common.EXIT_USAGE_ERROR

    @pytest.mark.parametrize("bad_id", TRAVERSAL_IDS)
    def test_inspection_commands_reject_invalid_run_id(self, tmp_path: Path, monkeypatch, bad_id: str) -> None:
        runs_dir = tmp_path / "runs"
        sessions_dir = tmp_path / "sessions"
        runs_dir.mkdir()
        sessions_dir.mkdir()
        secret = tmp_path / "secret"
        (secret / "code").mkdir(parents=True)
        (secret / "code" / "signal_engine.py").write_text("SECRET = 1\n", encoding="utf-8")
        (secret / "artifacts").mkdir(parents=True)
        (secret / "artifacts" / "strategy.pine").write_text("// SECRET\n", encoding="utf-8")
        (secret / "state.json").write_text('{"status":"success"}', encoding="utf-8")

        monkeypatch.setattr(cmd_common, "RUNS_DIR", runs_dir)
        monkeypatch.setattr(cmd_common, "SESSIONS_DIR", sessions_dir)

        assert cmd_inspection.cmd_show(bad_id) == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection.cmd_code(bad_id) == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection.cmd_pine(bad_id) == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection.cmd_trace(bad_id) == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection._thread_entries_for_run(bad_id) == []

    def test_inspection_rejects_symlinked_run_dir(self, tmp_path: Path, monkeypatch) -> None:
        runs_dir = tmp_path / "runs"
        sessions_dir = tmp_path / "sessions"
        runs_dir.mkdir()
        sessions_dir.mkdir()
        secret = tmp_path / "secret"
        (secret / "code").mkdir(parents=True)
        (secret / "code" / "signal_engine.py").write_text("SECRET = 1\n", encoding="utf-8")
        (secret / "artifacts").mkdir(parents=True)
        (secret / "artifacts" / "strategy.pine").write_text("// SECRET\n", encoding="utf-8")
        (runs_dir / "linked").symlink_to(secret)
        (sessions_dir / "linked").symlink_to(secret)

        monkeypatch.setattr(cmd_common, "RUNS_DIR", runs_dir)
        monkeypatch.setattr(cmd_common, "SESSIONS_DIR", sessions_dir)

        assert cmd_inspection.cmd_show("linked") == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection.cmd_code("linked") == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection.cmd_pine("linked") == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection.cmd_trace("linked") == cmd_common.EXIT_USAGE_ERROR
        assert cmd_inspection._thread_entries_for_run("linked") == []


class TestSessionStoreIdValidation:
    @pytest.mark.parametrize("bad_id", TRAVERSAL_IDS)
    def test_rejects_invalid_session_id(self, tmp_path: Path, bad_id: str) -> None:
        store = SessionStore(tmp_path / "sessions")

        with pytest.raises(ValueError, match="invalid session_id"):
            store.create_session(Session(session_id=bad_id, title="x"))
        with pytest.raises(ValueError, match="invalid session_id"):
            store.get_session(bad_id)
        with pytest.raises(ValueError, match="invalid session_id"):
            store.update_session(Session(session_id=bad_id, title="x"))
        with pytest.raises(ValueError, match="invalid session_id"):
            store.delete_session(bad_id)
        with pytest.raises(ValueError, match="invalid session_id"):
            store.thread_path(bad_id)

    @pytest.mark.parametrize("bad_id", TRAVERSAL_IDS)
    def test_rejects_invalid_attempt_id(self, tmp_path: Path, bad_id: str) -> None:
        store = SessionStore(tmp_path / "sessions")
        store.create_session(Session(session_id="valid-session", title="ok"))

        with pytest.raises(ValueError, match="invalid attempt_id"):
            store.create_attempt(Attempt(session_id="valid-session", attempt_id=bad_id, prompt="p"))
        with pytest.raises(ValueError, match="invalid attempt_id"):
            store.get_attempt("valid-session", bad_id)
        with pytest.raises(ValueError, match="invalid attempt_id"):
            store.update_attempt(Attempt(session_id="valid-session", attempt_id=bad_id, prompt="p"))
