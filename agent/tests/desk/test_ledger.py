"""Exercise Desk snapshot storage through its file-backed public methods."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import Barrier

import pytest

from src.desk import ledger as ledger_module
from src.desk.contracts import ArtifactRef, EvidenceKind, EvidenceRecord
from src.desk.ledger import FileEvidenceLedger, _computation_binding, evidence_content_hash
from tests.module_os_helpers import patch_module_os


AS_OF = datetime(2026, 12, 10, tzinfo=timezone.utc)


def _record(evidence_id, **changes):
    record = EvidenceRecord(**({
        "evidence_id": evidence_id,
        "kind": EvidenceKind.OBSERVATION,
        "subject": "DEMO",
        "source": "fixture",
        "locator": "fixture#facts",
        "value": {"series": [{"label": "观测", "value": 17.2}]},
        "retrieved_at": AS_OF + timedelta(hours=1),
        "observed_at": AS_OF,
        "available_at": AS_OF,
        "content_hash": "",
        "visibility": {"role"},
    } | changes))
    return replace(record, content_hash=evidence_content_hash(record))


def _with_receipt(ledger, snapshot, record):
    root = ledger.run_dir.parent
    locator = f"nodes/{record.subject}/compute/receipts/{record.evidence_id}/receipt.json"
    path = root / locator
    path.parent.mkdir(parents=True)
    output = b"{}"
    (path.parent / "metrics.json").write_bytes(output)
    data = {
        "tool": record.source, "status": "ok", "evidence": _computation_binding(record, snapshot.snapshot_id),
        "outputs": {"metrics.json": sha256(output).hexdigest()},
    }
    path.write_text(json.dumps(data))
    receipt = ArtifactRef(
        node_id=record.subject, port="execution_receipt", locator=locator, schema="compute_receipt/v1",
        revision=1, content_hash=sha256(path.read_bytes()).hexdigest(), snapshot_id=snapshot.snapshot_id,
    )
    record = replace(record, locator=locator, execution_receipt=receipt)
    return replace(record, content_hash=evidence_content_hash(record))


@pytest.fixture
def ledger(tmp_path):
    """Create an isolated ledger with an authorized role."""
    return FileEvidenceLedger(tmp_path / "run", as_of=AS_OF, node_grants={"role": True})


def test_chain_and_records_survive_reopening(tmp_path, ledger):
    """Restore the head, cumulative evidence and exact pinned snapshots."""
    with pytest.raises(LookupError):
        ledger.get_snapshot()
    observation = _record("observation")
    first = ledger.publish((observation,), parent_snapshot_id=None)
    calculation = _with_receipt(ledger, first, _record(
        "calculation", kind=EvidenceKind.COMPUTATION, parent_evidence_ids={"observation"},
        subject="role", source="backtest", venue="fixture-venue", field="return", unit="percent",
        currency="USD", adjustment="total-return",
        available_at=AS_OF.astimezone(timezone(timedelta(hours=8))),
    ))
    second = ledger.publish((calculation,), parent_snapshot_id=first.snapshot_id)

    reopened = FileEvidenceLedger(tmp_path / "run", as_of=AS_OF, node_grants={"role": True})
    assert reopened.get_snapshot(first.snapshot_id) == first
    assert reopened.get_snapshot() == second
    assert first.evidence_ids == {"observation"}
    assert second.evidence_ids == {"observation", "calculation"}
    assert (first.version, second.version, second.parent_snapshot_id) == (1, 2, first.snapshot_id)
    assert reopened.project(first.snapshot_id, node_id="role").records == (observation,)
    assert reopened.project(second.snapshot_id, node_id="role").records == (calculation, observation)
    replay = reopened.project(second.snapshot_id, node_id="role").records[0]
    assert replay.content_hash == evidence_content_hash(replay)
    with pytest.raises(FrozenInstanceError):
        first.version = 2
    with pytest.raises(TypeError):
        replay.value["series"][0]["value"] = 0
    with pytest.raises(LookupError, match="Unknown ledger snapshot"):
        reopened.get_snapshot("unpublished")
    wrong_cutoff = FileEvidenceLedger(
        tmp_path / "run", as_of=AS_OF + timedelta(seconds=1), node_grants={"role": True},
    )
    with pytest.raises(ValueError, match="Run cutoff"):
        wrong_cutoff.get_snapshot()

    archive = reopened.run_dir.parent / calculation.execution_receipt.locator
    archive.with_name("metrics.json").write_text('{"tampered": true}')
    assert reopened.project(second.snapshot_id, node_id="role").records == (observation,)


def test_publisher_seals_redacted_values_and_locator(ledger):
    """Reopen evidence and verify that its digest covers the scrubbed bytes."""
    credential = "synthetic-ledger-marker"
    raw = _record(
        "sealed", locator=f"fixture?api_key={credential}",
        value={"nested": [{"password": credential, "detail": f"Bearer {credential}"}]},
    )
    snapshot = ledger.publish((raw,), parent_snapshot_id=None)
    (record,) = ledger.project(snapshot.snapshot_id, node_id="role").records
    assert record.value["nested"][0]["password"] == "[redacted]"
    assert credential not in (ledger.run_dir / "ledger.json").read_text()
    assert record.content_hash == evidence_content_hash(record)
    assert record.content_hash != raw.content_hash


def test_citation_must_have_been_visible_in_producers_pinned_snapshot(tmp_path):
    """Reject unpublished-at-cutoff and producer-private citations as one atomic grant."""
    ledger = FileEvidenceLedger(tmp_path, as_of=AS_OF, node_grants={"role": True, "reader": True})
    permitted = _record("allowed")
    future = _record("future", available_at=AS_OF + timedelta(days=1))
    private = _record("private", visibility={"reader"})
    first = ledger.publish((permitted, future, private), parent_snapshot_id=None)
    ref = ArtifactRef(
        node_id="role", port="result", locator="artifact.json", schema="result/v1",
        revision=1, content_hash="artifact-seal", snapshot_id=first.snapshot_id,
    )
    for inaccessible in ("future", "private"):
        with pytest.raises(PermissionError, match="producer's projection"):
            ledger._grant_citations(ref, ("allowed", inaccessible), node_id="reader")
    assert ledger.get_snapshot() == first
    assert [record.evidence_id for record in ledger.project(first.snapshot_id, node_id="reader").records] == ["private"]


@pytest.mark.parametrize("previous_head", [False, True])
def test_process_crash_during_stage_leaves_published_history_intact(tmp_path, ledger, previous_head):
    """Leave partial bytes in the real staged file and reopen after a hard exit."""
    parent = ledger.publish((_record("first"),), parent_snapshot_id=None) if previous_head else None
    run_dir = tmp_path / "run"
    path = run_dir / "ledger.json"
    original_bytes = path.read_bytes() if previous_head else None
    child = """
import os
import sys
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from src.desk import ledger

def crash(_state, handle, **_kwargs):
    handle.write('{"partial":')
    handle.flush()
    os.fsync(handle.fileno())
    os._exit(73)

store = ledger.FileEvidenceLedger(Path(sys.argv[1]), as_of=datetime.fromisoformat(sys.argv[2]), node_grants={})
ledger.json = SimpleNamespace(dumps=ledger.json.dumps, loads=ledger.json.loads, dump=crash)
store.publish((), parent_snapshot_id=sys.argv[3] or None)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(run_dir), AS_OF.isoformat(), parent.snapshot_id if parent else ""],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=10, check=False,
    )
    assert result.returncode == 73, result.stderr.decode()
    assert [item.read_text() for item in run_dir.glob(".ledger-*.tmp")] == ['{"partial":']

    reopened = FileEvidenceLedger(run_dir, as_of=AS_OF, node_grants={"role": True})
    if previous_head:
        assert path.read_bytes() == original_bytes
        assert reopened.get_snapshot() == parent
    else:
        assert not path.exists()
        with pytest.raises(LookupError):
            reopened.get_snapshot()
    next_snapshot = reopened.publish((_record("after-crash"),), parent_snapshot_id=parent.snapshot_id if parent else None)
    assert reopened.get_snapshot() == next_snapshot
    assert next_snapshot.version == (2 if previous_head else 1)


def test_replace_failure_keeps_previous_ledger_and_removes_stage(tmp_path, ledger, monkeypatch):
    """Commit through replace and leave the previous version readable on failure."""
    first = ledger.publish((_record("first"),), parent_snapshot_id=None)
    run_dir = tmp_path / "run"
    path = run_dir / "ledger.json"
    original = path.read_bytes()

    def fail_replace(staged, destination):
        assert staged.parent == destination.parent == run_dir
        assert staged != destination == path
        assert staged.is_file()
        raise OSError("injected ledger replace failure")

    with monkeypatch.context() as patch:
        patch_module_os(patch, ledger_module, replace=fail_replace)
        with pytest.raises(OSError, match="injected ledger replace failure"):
            ledger.publish((_record("next"),), parent_snapshot_id=first.snapshot_id)

    assert path.read_bytes() == original
    assert list(run_dir.iterdir()) == [path]
    reopened = FileEvidenceLedger(run_dir, as_of=AS_OF, node_grants={"role": True})
    assert reopened.get_snapshot() == first
    assert reopened.project(first.snapshot_id, node_id="role").records == (_record("first"),)
    second = reopened.publish((_record("next"),), parent_snapshot_id=first.snapshot_id)
    assert reopened.get_snapshot() == second


def test_publish_rejects_stale_parent_duplicate_ids_and_bad_hash(ledger):
    """Reject the entire batch for each invalid publication."""
    record = _record("original")
    first = ledger.publish((record,), parent_snapshot_id=None)
    new = _record("new")
    with pytest.raises(ValueError, match="current ledger head"):
        ledger.publish((new,), parent_snapshot_id=None)
    with pytest.raises(ValueError, match="duplicate ledger evidence ID"):
        ledger.publish((new, record), parent_snapshot_id=first.snapshot_id)
    with pytest.raises(ValueError, match="duplicate ledger evidence ID"):
        ledger.publish((new, new), parent_snapshot_id=first.snapshot_id)
    with pytest.raises(ValueError, match="Evidence content hash mismatch"):
        ledger.publish((replace(new, value={"changed": True}),), parent_snapshot_id=first.snapshot_id)
    assert ledger.get_snapshot() == first


@pytest.mark.parametrize("field, tampered, message", [
    ("value", {"replaced": True}, "Evidence content hash mismatch"),
    ("visibility", ["role", "outsider"], "Evidence content hash mismatch"),
    ("snapshot_id", "forged", "Ledger snapshot hash mismatch"),
])
def test_reads_reject_tampering(tmp_path, ledger, field, tampered, message):
    """Verify content and snapshot hashes on each public read."""
    snapshot = ledger.publish((_record("original"),), parent_snapshot_id=None)
    path = tmp_path / "run" / "ledger.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    entry = state["snapshots"][0]
    target = entry if field == "snapshot_id" else entry["records"][0]
    target[field] = tampered
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        ledger.get_snapshot()
    with pytest.raises(ValueError, match=message):
        ledger.project(snapshot.snapshot_id, node_id="role")


def test_projection_applies_current_grants_visibility_and_cutoff(tmp_path):
    """Keep role-specific records isolated and share equal debate views."""
    grants = {"role": True, "bull": True, "bear": True, "denied": False}
    ledger = FileEvidenceLedger(tmp_path / "run", as_of=AS_OF, node_grants=grants)
    future = AS_OF + timedelta(seconds=1)
    shared = _record("shared", visibility={"role", "bull", "bear"})
    gap = _record("gap", kind=EvidenceKind.FAILURE, available_at=None, observed_at=None)
    first = ledger.publish((
        shared, gap,
        _record("future-observation", observed_at=future),
        _record("future-availability", available_at=future),
        _record("unknown-availability", available_at=None),
        _record("no-visibility", visibility=set()),
    ), parent_snapshot_id=None)
    role = ledger.project(first.snapshot_id, node_id="role")
    bull = ledger.project(first.snapshot_id, node_id="bull")
    bear = ledger.project(first.snapshot_id, node_id="bear")
    assert role.records == (gap, shared)
    assert role.as_of == AS_OF
    assert bull.records == bear.records == (shared,)
    assert len(role.projection_hash) == 64
    assert bull.projection_hash == bear.projection_hash != role.projection_hash

    second = ledger.publish((_record("late", visibility={"bull"}),), parent_snapshot_id=first.snapshot_id)
    assert ledger.project(first.snapshot_id, node_id="bull") == bull
    assert ledger.project(second.snapshot_id, node_id="bull").projection_hash != bull.projection_hash
    assert ledger.project(second.snapshot_id, node_id="role").projection_hash == role.projection_hash
    with pytest.raises(LookupError, match="Unknown ledger consumer"):
        ledger.project(first.snapshot_id, node_id="unknown")
    with pytest.raises(PermissionError, match="Ledger projection denied"):
        ledger.project(first.snapshot_id, node_id="denied")
    grants["role"] = False
    with pytest.raises(PermissionError, match="Ledger projection denied"):
        ledger.project(first.snapshot_id, node_id="role")


def test_concurrent_publishes_with_same_parent_commit_once(ledger):
    """Enforce the head comparison inside the writer lock."""
    first = ledger.publish((_record("first"),), parent_snapshot_id=None)
    ready = Barrier(2)

    def append(evidence_id):
        ready.wait(timeout=5)
        return ledger.publish((_record(evidence_id),), parent_snapshot_id=first.snapshot_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(append, evidence_id) for evidence_id in ("second-a", "second-b")]
        errors = [future.exception(timeout=5) for future in futures]
        committed = [future.result() for future, error in zip(futures, errors) if error is None]
    assert len(committed) == 1
    assert ledger.get_snapshot() == committed[0]
    assert len(committed[0].evidence_ids) == 2
    error, = [error for error in errors if error is not None]
    assert isinstance(error, ValueError)
    assert "current ledger head" in str(error)


def test_computation_availability_follows_pinned_visible_inputs(tmp_path):
    """An execution after the historical cutoff cannot expose future or private inputs."""
    ledger = FileEvidenceLedger(tmp_path / "run", as_of=AS_OF, node_grants={"role": True, "editor": True})
    first = ledger.publish((
        _record("shared", visibility={"role", "editor"}),
        _record("private", visibility={"role"}),
        _record("future", visibility={"role", "editor"}, available_at=AS_OF + timedelta(seconds=1)),
        _record("failure", kind=EvidenceKind.FAILURE, visibility={"role", "editor"}, available_at=None),
    ), parent_snapshot_id=None)
    def computation(key, *parents, snapshot=first):
        return _with_receipt(ledger, snapshot, _record(
            key, kind=EvidenceKind.COMPUTATION, parent_evidence_ids=set(parents), observed_at=None,
            available_at=AS_OF, subject="role", source="backtest", visibility={"role", "editor"},
        ))

    intermediate = ledger.publish((computation("valid", "shared"),), parent_snapshot_id=first.snapshot_id)
    second = ledger.publish((
        computation("derived", "valid", snapshot=intermediate), computation("hidden", "private"),
        computation("too-late", "future"), computation("missing", "absent"), computation("failed-input", "failure"),
        computation("cycle-a", "cycle-b"), computation("cycle-b", "cycle-a"),
    ), parent_snapshot_id=intermediate.snapshot_id)
    assert {row.evidence_id for row in ledger.project(first.snapshot_id, node_id="editor").records} == {
        "failure", "shared",
    }
    assert {row.evidence_id for row in ledger.project(second.snapshot_id, node_id="editor").records} == {
        "failure", "shared", "valid", "derived",
    }
    assert {row.evidence_id for row in ledger.project(second.snapshot_id, node_id="role").records} == {
        "failure", "shared", "private", "valid", "derived", "hidden",
    }


def test_historical_refetch_marker_remains_hashed_and_readable(ledger):
    ledger.publish((_record("archived"),), parent_snapshot_id=None)
    path = ledger._path
    raw = json.loads(path.read_bytes())
    entry = raw["snapshots"][0]
    del entry["snapshot_id"]
    entry["refetch"] = {"fetch_id": "old-ticket", "reason": "cross-check"}
    entry["snapshot_id"] = ledger_module._digest(entry)
    path.write_text(json.dumps(raw))
    before = path.read_bytes()
    reopened = FileEvidenceLedger(ledger.run_dir, as_of=AS_OF, node_grants={"role": True})
    assert reopened.get_snapshot().evidence_ids == {"archived"}
    assert path.read_bytes() == before
    entry["refetch"]["reason"] = "modified"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="hash mismatch"):
        reopened.get_snapshot()
