"""Local inspection and credential cleanup must stay in their own trees."""

from types import SimpleNamespace

import pytest

from cli.commands import common, inspection, live
from src.session.store import SessionStore


@pytest.mark.parametrize("key", ["..", "../sibling", "nested/name", r"nested\name", "linked"])
def test_record_boundaries(tmp_path, monkeypatch, key):
    root = tmp_path / "records"
    store = SessionStore(root)
    (root / "linked").symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(common, "RUNS_DIR", root)
    monkeypatch.setattr(common, "SESSIONS_DIR", root)
    with pytest.raises(ValueError):
        store.thread_path(key)
    assert inspection._local_record(root, key) is None
    assert inspection.cmd_pine(key) == 1
    assert inspection._thread_entries_for_run(key) == []
    assert store.thread_path("valid_1-2") == root / "valid_1-2/thread.jsonl"


@pytest.mark.parametrize("case", ["external", "broker", "linked", "failure"])
def test_revoke_refuses_unsafe_cache_before_mutating(tmp_path, monkeypatch, case):
    base = tmp_path / "live/broker"
    base.mkdir(parents=True)
    mandate = base / "mandate.json"
    mandate.write_text("{}")
    outside = tmp_path / "other"
    outside.mkdir()
    cache = base / "oauth"
    if case == "linked":
        cache.symlink_to(outside, target_is_directory=True)
    else:
        cache.mkdir()
    if case == "failure":
        def fail(path):
            raise PermissionError
        monkeypatch.setattr(common.shutil, "rmtree", fail)
    target = {"external": outside, "broker": base}.get(case, cache)
    monkeypatch.setattr("src.live.paths.get_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(live, "_live_server_config", lambda key: SimpleNamespace(auth=SimpleNamespace(cache_dir=target)))
    assert live.cmd_live_revoke("broker") == common.EXIT_RUN_FAILED
    assert mandate.exists() and outside.exists() and cache.exists()
