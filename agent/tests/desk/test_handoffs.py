"""Transfer real producer files while retaining exact computation provenance."""

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from src.desk.handoffs import deliver_handoffs, export_handoffs
from src.desk.ledger import _computation_binding


@pytest.fixture
def spaces(tmp_path):
    source = tmp_path / "nodes" / "attempt-a"
    target = tmp_path / "nodes" / "attempt-b"
    source.mkdir(parents=True)
    target.mkdir()
    return tmp_path, source, target


def _binding(**changes):
    return {"source": "research", "path": "research.md", "copy_to": "report/research.md", "execution": False,
            **changes}


def _deliver(spaces, binding=None, **changes):
    run, _, target = spaces
    previous = {"research": {"status": "complete", "attempt_id": "attempt-a", **changes}}
    return deliver_handoffs(run, target, (binding or _binding(),), previous)


def _calculation(source):
    directory = source / "compute/receipts/result"
    directory.mkdir(parents=True)
    data = b'{"var":0.02}'
    (directory / "metrics.json").write_bytes(data)
    (directory / "compute.py").write_text('print("verified")')
    ref = SimpleNamespace(node_id=source.name, locator=str(directory.relative_to(source.parent.parent) / "receipt.json"),
                          snapshot_id="S1", content_hash="")
    record = SimpleNamespace(execution_receipt=ref, evidence_id="E1", parent_evidence_ids=frozenset({"E0"}),
                             value={"var": 0.02})
    receipt = {"status": "ok", "outputs": {name: sha256((directory / name).read_bytes()).hexdigest()
                                            for name in ["metrics.json", "compute.py"]},
               "evidence": _computation_binding(record, ref.snapshot_id)}
    raw = json.dumps(receipt).encode()
    (directory / "receipt.json").write_bytes(raw)
    ref.content_hash = sha256(raw).hexdigest()
    return record, directory, data


def test_authored_file_copies_exactly_with_provenance_and_never_executes(spaces):
    _, source, target = spaces
    raw = b"# Research\nAn explicit result.\n"
    (source / "research.md").write_bytes(raw)
    (source / "thread.jsonl").write_text("")
    exported = export_handoffs(source)
    assert [f["path"] for f in exported] == ["research.md"]
    entries = _deliver(spaces)
    assert (target / "report/research.md").read_bytes() == raw
    assert entries[0]["sha256"] == sha256(raw).hexdigest()
    assert entries[0]["execution"] is None
    assert _deliver(spaces) == entries
    with pytest.raises(ValueError, match="computation receipt"):
        _deliver(spaces, _binding(copy_to="other.md", execution=True))


def test_real_computation_receipt_exports_named_results_and_replay_method(spaces):
    _, source, target = spaces
    record, directory, raw = _calculation(source)
    files = export_handoffs(source, records=[record])
    assert {"metrics.json", "compute.py"} <= {f["path"] for f in files}
    out = _deliver(spaces, _binding(path="metrics.json", copy_to="metrics.json", execution=True))
    assert (target / "metrics.json").read_bytes() == raw
    assert out[0]["execution"]["evidence_id"] == "E1"
    (directory / "receipt.json").write_text('{}')
    with pytest.raises(ValueError, match="receipt changed"):
        _deliver(spaces, _binding(path="metrics.json", copy_to="new.json", execution=True))


def test_modified_computation_does_not_get_an_execution_label(spaces):
    _, source, _ = spaces
    record, directory, _ = _calculation(source)
    (directory / "metrics.json").write_text('{}')
    with pytest.raises(ValueError, match="differs from its receipt"):
        export_handoffs(source, records=[record])


def test_tampering_sealed_copy_and_consumer_existing_file_is_refused(spaces):
    _, source, target = spaces
    (source / "research.md").write_text("original")
    files = export_handoffs(source)
    _deliver(spaces)
    (target / "report/research.md").write_text("consumer change")
    with pytest.raises(ValueError, match="overwrite"):
        _deliver(spaces)
    archive = source.parent / ".handoffs" / files[0]["archive"]
    archive.write_text("forged source")
    with pytest.raises(ValueError, match="changed after publication"):
        _deliver(spaces)


@pytest.mark.parametrize("binding", [
    _binding(path="../outside.txt"), _binding(copy_to="../overwrite"), _binding(copy_to="/tmp/outside"),
    _binding(path="thread.jsonl"), _binding(copy_to="state.json"), _binding(path="compute/*.json"),
])
def test_selections_cannot_escape_or_address_runtime_records(spaces, binding):
    _, source, _ = spaces
    (source / "research.md").write_text("note")
    export_handoffs(source)
    with pytest.raises(ValueError):
        _deliver(spaces, binding)


def test_symlink_and_incomplete_producer_cannot_supply_artifacts(spaces):
    run, source, target = spaces
    outside = run / "outside"
    outside.write_text("outside")
    (source / "research.md").symlink_to(outside)
    assert export_handoffs(source) == []
    with pytest.raises(ValueError, match="absent"):
        _deliver(spaces)
    with pytest.raises(ValueError, match="not completed"):
        _deliver(spaces, status="partial")
    (target / "linked").symlink_to(outside.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        _deliver(spaces, _binding(copy_to="linked/research.md"))


def test_wildcard_preserves_paths_and_producer_identity(spaces):
    _, source, target = spaces
    (source / "deep").mkdir()
    (source / "research.md").write_text("report")
    (source / "deep/result.csv").write_text("x\n1\n")
    export_handoffs(source)
    entries = _deliver(spaces, _binding(path="*", copy_to="upstream/research"))
    assert len(entries) == 2
    assert (target / "upstream/research/deep/result.csv").read_text() == "x\n1\n"
    assert all(e["attempt_id"] == "attempt-a" for e in entries)


def test_inherited_inputs_cannot_be_republished_as_own_outputs(spaces):
    _, source, target = spaces
    (source / "research.md").write_text("producer")
    export_handoffs(source)
    _deliver(spaces)
    (target / "review.md").write_text("review")
    assert [item["path"] for item in export_handoffs(target)] == ["review.md"]


def test_authored_hardlink_cannot_be_exported(spaces):
    run, source, _ = spaces
    secret = run / "outside"
    secret.write_bytes(b"outside")
    (source / "research.md").hardlink_to(secret)
    with pytest.raises(ValueError, match="hard links"):
        export_handoffs(source)


def test_successful_script_artifact_keeps_host_execution_record(spaces):
    _, source, target = spaces
    raw = b'{"answer":42}'
    (source / "result.json").write_bytes(raw)
    calls = [
        {"type": "assistant", "turn_id": "T1", "tool_calls": [
            {"id": "call1", "function": {"name": "bash"}}]},
        {"type": "tool_result", "turn_id": "T1", "tool_call_id": "call1", "status": "ok",
         "content": json.dumps({"status": "ok", "exit_code": 0,
                                "artifacts": [{"path": "result.json", "sha256": sha256(raw).hexdigest()}]})},
    ]
    (source / "thread.jsonl").write_text("\n".join(map(json.dumps, calls)))
    export_handoffs(source)
    delivered = _deliver(spaces, _binding(path="result.json", copy_to="result.json", execution=True))
    assert delivered[0]["execution"]["call_id"] == "call1"
    assert (target / "result.json").read_bytes() == raw


def test_failed_script_output_remains_authored_and_cannot_claim_execution(spaces):
    _, source, _ = spaces
    (source / "research.md").write_text("partial")
    rows = [{"type": "assistant", "turn_id": "T1", "tool_calls": [
             {"id": "c", "function": {"name": "bash"}}]},
            {"type": "tool_result", "turn_id": "T1", "tool_call_id": "c", "status": "error",
             "content": json.dumps({"status": "error", "exit_code": 1,
                                    "artifacts": [{"path": "research.md",
                                                   "sha256": sha256(b"partial").hexdigest()}]})}]
    (source / "thread.jsonl").write_text("\n".join(map(json.dumps, rows)))
    export_handoffs(source)
    with pytest.raises(ValueError, match="computation receipt"):
        _deliver(spaces, _binding(execution=True))


def test_checkpoint_reuse_verifies_artifact_snapshot_and_execution(spaces):
    from src.desk.handoffs import verify_exports

    run, source, _ = spaces
    record, _, _ = _calculation(source)
    artifacts = export_handoffs(source, records=[record])
    verify_exports(run, source.name, artifacts)
    changed = [dict(row) for row in artifacts]
    changed[0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="metadata changed"):
        verify_exports(run, source.name, changed)
    (source.parent / ".handoffs" / artifacts[0]["archive"]).write_text("changed")
    with pytest.raises(ValueError, match="snapshot changed"):
        verify_exports(run, source.name, artifacts)


def test_report_handoffs_follow_current_producer_and_protect_consumer_edits(spaces):
    from threading import RLock
    from src.desk.handoffs import deliver_lead_handoffs

    run, source, _ = spaces
    lead_work = run / "nodes/lead"
    lead_work.mkdir()
    (source / "research.md").write_text("first")
    export_handoffs(source)
    worker = SimpleNamespace(directory=run, lock=RLock(),
                             playbook=SimpleNamespace(lead_handoffs=(_binding(),)),
                             attempts={"research": {"status": "complete", "attempt_id": "attempt-a"}})
    first, = deliver_lead_handoffs(worker)
    assert first["attempt_id"] == "attempt-a"
    assert (run / first["path"]).read_text() == "first"
    revised = run / "nodes/attempt-c"
    revised.mkdir()
    (revised / "research.md").write_text("revised")
    export_handoffs(revised)
    worker.attempts["research"]["attempt_id"] = "attempt-c"
    assert deliver_lead_handoffs(worker)[0]["attempt_id"] == "attempt-c"
    assert (lead_work / "report/research.md").read_text() == "revised"
    (lead_work / "report/research.md").write_text("consumer's own revision")
    newest = run / "nodes/attempt-d"
    newest.mkdir()
    (newest / "research.md").write_text("newest")
    export_handoffs(newest)
    worker.attempts["research"]["attempt_id"] = "attempt-d"
    with pytest.raises(ValueError, match="handoff failed"):
        deliver_lead_handoffs(worker)
    assert worker.lead_handoff_error
    worker.attempts["research"]["status"] = "partial"
    assert deliver_lead_handoffs(worker) == []
    assert worker.lead_handoff_error


def test_evidence_kind_selection_preserves_identity_and_transitive_observations_only():
    from src.desk.contracts import EvidenceKind
    from src.desk.handoffs import select_handoff_evidence

    def row(kind, source):
        return SimpleNamespace(kind=kind, source=source)

    records = {"O1": row(EvidenceKind.OBSERVATION, "get_market_data"),
               "C1": row(EvidenceKind.COMPUTATION, "quantlib_call"),
               "A1": row(EvidenceKind.ANALYSIS, "delegate_reply"),
               "O0": row(EvidenceKind.OBSERVATION, "get_stock_news"),
               "C0": row(EvidenceKind.COMPUTATION, "quantlib_call"),
               "A0": row(EvidenceKind.ANALYSIS, "delegate_reply"),
               "F1": row(EvidenceKind.FAILURE, "get_market_data")}
    previous = {"collect": {"status": "complete", "attempt_id": "A", "answer_id": "A1",
                             "evidence_ids": ["O1", "C1", "F1"],
                             "inherited_evidence_ids": ["O0", "C0", "A0"]}}
    specs = ({"source": "collect", "kinds": ["observation"]},)
    selected = select_handoff_evidence(specs, previous, records)
    assert set(selected) == {"O0", "O1"}
    assert selected["O1"] is records["O1"]
    assert set(select_handoff_evidence(({"source": "collect", "kinds": ["calculation", "analysis"]},),
                                     previous, records)) == {"C1", "A1"}
    with pytest.raises(ValueError, match="Blind"):
        select_handoff_evidence(specs, previous, records, blind=True)
    previous["collect"]["needs_review"] = True
    with pytest.raises(ValueError, match="superseded"):
        select_handoff_evidence(specs, previous, records)


def test_legacy_observation_binding_delivers_original_data_through_real_desk_runtime(monkeypatch, tmp_path):
    from dataclasses import replace
    from src.desk import lead
    from .test_lead import _answer, _await_finish, _call, _playbook, _provider, _step, _tool_message
    from .test_lead import sandbox as sandbox_fixture

    # Reuse the existing controlled registry and a real Desk run; no external model call.
    store = sandbox_fixture.__wrapped__(tmp_path, monkeypatch)
    consumed = []

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            return (_call("delegate", steps=["collect", "review"]) if result is None
                    else _answer("The reviewer checked the original observation."))
        payload = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        if payload["assignment"] == "Assignment: collect":
            return _call("get_stock_news") if result is None else _answer("Source observation [E1].")
        if result is None:
            assert [r["id"] for r in payload["shared_evidence"]] == ["E1"]
            return _call("read_evidence", ids=["E1"])
        data = json.loads(result.split("\n", 1)[-1])
        consumed.append(data["evidence"]["E1"]["close"])
        return _answer("The original source record is available [E1].")

    _provider(monkeypatch, script)
    reviewer = replace(_step("review", after=("collect",)),
                       evidence_handoffs=({"source": "collect", "kinds": ["observation"]},))
    run_id = lead.start_desk_run(_playbook(_step("collect"), reviewer), as_of=None, budget=lead.RunBudget())
    view = _await_finish(store, run_id)
    assert view.status == "complete", view
    assert consumed == [42]
    reviewer_status = next(row for row in view.subtasks if row["step_id"] == "review")
    assert reviewer_status["inherited_evidence_ids"] == ["E1"]
