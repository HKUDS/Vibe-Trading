"""Rotation must serialize against concurrent writers of the same ledger."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

import src.governance.ledger as ledger_mod
from src.governance.ledger import (
    append_record,
    rotate_if_needed,
    verify_chain_with_archives,
)


def test_rotation_serializes_a_concurrent_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "audit_chain.jsonl"
    append_record(path, {"n": 0}, fsync=False)
    append_record(path, {"n": 1}, fsync=False)

    rotation_verifying = threading.Event()
    release_rotation = threading.Event()
    original_verify = ledger_mod.verify_chain_with_archives

    def paused_verify(ledger_path: Path):
        rotation_verifying.set()
        release_rotation.wait(timeout=10)
        return original_verify(ledger_path)

    monkeypatch.setattr(ledger_mod, "verify_chain_with_archives", paused_verify)

    rotation_result: dict[str, object] = {}
    append_result: dict[str, object] = {}
    append_done = threading.Event()

    def run_rotation() -> None:
        try:
            rotation_result["archive"] = rotate_if_needed(path, max_bytes=1, fsync=False)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            rotation_result["error"] = exc

    def run_append() -> None:
        try:
            append_result["record"] = append_record(path, {"n": 2}, fsync=False)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            append_result["error"] = exc
        finally:
            append_done.set()

    rotation = threading.Thread(target=run_rotation)
    appender = threading.Thread(target=run_append)
    try:
        rotation.start()
        assert rotation_verifying.wait(timeout=10), "rotation never reached verification"

        appender.start()
        # Rotation is paused mid-critical-section. The append must wait for
        # the ledger lock instead of slipping into the old active file.
        assert not append_done.wait(timeout=1.0), "append ran while rotation held the ledger"
    finally:
        release_rotation.set()
        rotation.join(timeout=10)
        appender.join(timeout=10)

    assert not rotation.is_alive()
    assert not appender.is_alive()
    assert "error" not in rotation_result, rotation_result.get("error")
    assert "error" not in append_result, append_result.get("error")

    archive = rotation_result["archive"]
    assert isinstance(archive, Path) and archive.exists()
    assert path.exists()
    active_records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["n"] for record in active_records] == [2]
    assert active_records[0]["seq"] == 3
    result = verify_chain_with_archives(path)
    assert result.ok is True, result.first_break
    assert result.record_count == 3
