"""Entry points share validation, persistence, authentication and failure semantics."""

import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from src.research_lab import service
from src.api.research_lab_routes import register_research_lab_routes
from src.tools.research_lab_tool import ResearchLabTool
from tests.module_os_helpers import patch_module_os


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    monkeypatch.setattr(service, "get_runs_dir", lambda: tmp_path)
    return tmp_path


def test_audit_job_and_tool_keep_full_report_and_bounded_response(isolated, monkeypatch):
    import src.factors.audit

    rows = [{"id": f"factor_{i}", "valid": True, "notes": "x" * 100} for i in range(100)]
    monkeypatch.setattr(
        src.factors.audit,
        "audit_factors",
        lambda ids: {"kind": "factor_audit", "count": 100, "rows": rows, "finding_count": 0},
    )
    state = service.run("factor_audit", {})
    assert state["status"] == "completed"
    assert service.get_job(state["id"])["result"]["rows"] == rows
    reply = ResearchLabTool().execute(action="show", request={"job_id": state["id"]})
    assert len(reply) <= 9000
    assert json.loads(reply)["summary"]["count"] == 100
    assert json.loads(reply)["report_sha256"] == state["report_sha256"]
    assert Path(json.loads(reply)["report_path"]).is_file()


def test_interrupted_worker_does_not_remain_running(isolated, monkeypatch):
    state = service.create_job("factor_audit", {})
    monkeypatch.setattr(service, "pid_is_running", lambda pid: False)
    assert service.get_job(state["id"])["status"] == "failed"
    assert "interrupted" in service.get_job(state["id"])["error"]


def test_interrupted_worker_cannot_adopt_uncommitted_report(isolated, monkeypatch):
    state = service.create_job("factor_audit", {})
    root = service.job_root(state["id"])
    service._write(root / "study.json", dict(state, status="running"))
    service._write(root / "report.json", {"kind": "factor_audit", "count": 999})
    monkeypatch.setattr(service, "pid_is_running", lambda pid: False)
    monkeypatch.setattr(service, "_link_to_projects", lambda *_: pytest.fail("linked uncommitted report"))
    recovered = service.get_job(state["id"])
    assert recovered["status"] == "failed" and "result" not in recovered
    assert service.get_job(state["id"]) == recovered
    assert service.archived_study(root) is None


def test_poll_does_not_overwrite_completion_when_worker_exits(isolated, monkeypatch):
    state = service.create_job("factor_audit", {})
    path = service.job_root(state["id"]) / "study.json"
    completed = {**state, "status": "completed", "result": {"kind": "factor_audit", "count": 0}}

    def finish_before_exit(pid):
        service._write(path, completed)
        return False

    monkeypatch.setattr(service, "pid_is_running", finish_before_exit)
    assert service.get_job(state["id"]) == completed
    assert json.loads(path.read_text()) == completed


def test_report_survives_interruption_before_final_status(isolated, monkeypatch):
    import src.factors.audit

    report = {"kind": "factor_audit", "count": 0, "rows": [], "finding_count": 0}
    monkeypatch.setattr(src.factors.audit, "audit_factors", lambda ids: report)
    state = service.create_job("factor_audit", {})
    identifier = state["id"]
    write = service._write

    def interrupt_final_status(path, payload):
        if path.name == "study.json" and payload["status"] == "completed":
            raise SystemExit()
        write(path, payload)

    with monkeypatch.context() as worker:
        worker.setattr(service, "_write", interrupt_final_status)
        with pytest.raises(SystemExit):
            service.execute_job(identifier)

    root = service.job_root(identifier)
    assert json.loads((root / "report.json").read_text()) == report
    assert service.get_job(identifier)["status"] == "running"

    monkeypatch.setattr(service, "pid_is_running", lambda pid: False)
    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    with TestClient(app) as client:
        response = client.get(f"/api/research-lab/jobs/{identifier}/report")
        assert response.status_code == 200
        assert response.json() == report
    assert service.get_job(identifier)["status"] == "completed"


def test_running_job_is_not_executed_twice(isolated, monkeypatch):
    state = service.create_job("factor_audit", {})
    root = service.job_root(state["id"])
    (root / "execution.lock").touch()
    assert service.execute_job(state["id"])["status"] == "pending"


def test_catalog_includes_research_runs_without_backtest_config(isolated):
    root = isolated / "research-run"
    root.mkdir()
    (root / "req.json").write_text('{"prompt":"task"}')
    (root / "thread.jsonl").write_text("{}\n")
    row = service.catalog()["runs"][0]
    assert row["id"] == "research-run"
    assert row["has_trace"] and not row["has_prices"]


@pytest.mark.parametrize(
    "malformed",
    [None, [{"codes": ["AAPL.US"]}], {"codes": "AAPL.US"}, {"codes": [42]}, {"signal_parameters": ["fast", 8]}],
)
def test_catalog_http_keeps_valid_runs_beside_malformed_metadata(isolated, malformed):
    broken = isolated / "zz-broken-run"
    broken.mkdir()
    broken_config = broken / "config.json"
    broken_config.write_text(json.dumps(malformed), encoding="utf-8")
    (broken / "req.json").write_text('{"prompt":"another task"}', encoding="utf-8")
    valid = isolated / "backtest-run"
    valid.mkdir()
    (valid / "config.json").write_text(
        '{"codes":["AAPL.US"],"start_date":"2026-10-01","signal_parameters":{"fast":8}}', encoding="utf-8"
    )
    replay = isolated / "replay-run"
    replay.mkdir()
    (replay / "req.json").write_text('{"prompt":"saved task"}', encoding="utf-8")
    (replay / "thread.jsonl").write_text("{}\n", encoding="utf-8")
    before = broken_config.read_bytes()

    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/research-lab/catalog")

    assert response.status_code == 200, response.text
    rows = {row["id"]: row for row in response.json()["runs"]}
    assert set(rows) == {"backtest-run", "replay-run"}
    assert rows["backtest-run"]["codes"] == ["AAPL.US"]
    assert rows["backtest-run"]["parameters"] == {"fast": 8}
    assert rows["replay-run"]["has_trace"] and not rows["replay-run"]["has_prices"]
    assert broken_config.read_bytes() == before


def test_catalog_checks_parameters_after_applying_saved_overrides(isolated, monkeypatch):
    monkeypatch.setattr(service, "constructor_defaults", lambda _source: {"threshold": float("nan")})

    paths = {}
    for name, parameters in (("default-only", {}), ("saved-override", {"threshold": 0.5})):
        root = isolated / name
        (root / "code").mkdir(parents=True)
        (root / "code/signal_engine.py").write_text("# synthetic strategy\n", encoding="utf-8")
        config = root / "config.json"
        config.write_text(json.dumps({"codes": ["AAPL.US"], "signal_parameters": parameters}), encoding="utf-8")
        paths[config] = config.read_bytes()
    replay = isolated / "replay"
    replay.mkdir()
    (replay / "req.json").write_text('{"prompt":"saved task"}', encoding="utf-8")

    rows = {row["id"]: row for row in service.catalog()["runs"]}
    assert set(rows) == {"saved-override", "replay"}
    assert rows["saved-override"]["parameters"] == {"threshold": 0.5}
    assert rows["replay"]["parameters"] == {}
    assert all(path.read_bytes() == content for path, content in paths.items())


def test_http_authentication_submission_and_report_recovery(isolated, monkeypatch):
    import src.factors.audit

    monkeypatch.setattr(
        src.factors.audit,
        "audit_factors",
        lambda ids: {"kind": "factor_audit", "count": 0, "rows": [], "finding_count": 0},
    )
    app = FastAPI()

    def auth():
        raise HTTPException(401, "not authenticated")

    def write_auth():
        raise HTTPException(403, "write denied")

    register_research_lab_routes(app, auth, write_auth)
    with TestClient(app) as client:
        assert client.get("/api/research-lab/catalog").status_code == 401
        assert client.post("/api/research-lab/jobs", json={"action": "factor_audit", "request": {}}).status_code == 403
        app.dependency_overrides[auth] = lambda: None
        app.dependency_overrides[write_auth] = lambda: None
        assert client.post("/api/research-lab/jobs", json={"action": "bad", "request": {}}).status_code == 422
        response = client.post("/api/research-lab/jobs", json={"action": "factor_audit", "request": {}})
        assert response.status_code == 202
        identifier = response.json()["id"]
        # TestClient drains the thread task as the context closes; polling is
        # read-only and recovers the same durable service result.
    state = service.get_job(identifier)
    if state["status"] == "pending":
        state = service.execute_job(identifier)
    assert state["status"] == "completed"
    with TestClient(app) as client:
        assert client.get(f"/api/research-lab/jobs/{identifier}/report").json()["kind"] == "factor_audit"
        assert client.get("/api/research-lab/jobs/../other").status_code == 404


def test_cli_parameter_grid_and_replay_case_listing(capsys):
    from src.research_lab.cli import parameter_candidates, dispatch
    import argparse

    assert len(parameter_candidates(["fast=10,20", "slow=40,60"])) == 4
    with pytest.raises(ValueError):
        parameter_candidates(["x=1,2,3,4", "y=1,2,3,4"])
    assert dispatch(argparse.Namespace(lab_command="cases")) == 0
    assert len(json.loads(capsys.readouterr().out)["cases"]) >= 21


@pytest.mark.parametrize(
    ("raw_content", "expected_fragment"),
    [
        (json.dumps([{"case_id": "research.example"}]), "binding[0].run_dir"),
        (json.dumps([{"case_id": "research.example", "run_dir": "/tmp/run"}, None]), "binding[1]"),
        (json.dumps({"case_id": "research.example", "run_dir": "/tmp/run"}), "JSON array"),
        ('[{"run_dir":"first","run_dir":"second","case_id":"research.example"}]', "Duplicate JSON field"),
        ("{not valid json", ""),
    ],
)
def test_cli_replay_bindings_malformed_input_emits_json_error(tmp_path, capsys, raw_content, expected_fragment):
    from src.research_lab.cli import dispatch
    import argparse

    bindings_file = tmp_path / "bindings.json"
    bindings_file.write_text(raw_content, encoding="utf-8")
    code = dispatch(
        argparse.Namespace(
            lab_command="replay",
            bindings=bindings_file,
            run_dir=None,
            case_ids=None,
            trace_dir=None,
            json=True,
        )
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"
    assert isinstance(payload["error"], str) and payload["error"]
    if expected_fragment:
        assert expected_fragment in payload["error"]


def test_catalog_does_not_read_an_escaping_strategy(isolated):
    outside = isolated / "outside.py"
    outside.write_text("class SignalEngine:\n    def __init__(self, secret=123):pass\n")
    root = isolated / "run"
    (root / "code").mkdir(parents=True)
    (root / "config.json").write_text('{"codes":["AAPL.US"]}')
    (root / "code/signal_engine.py").symlink_to(outside)
    assert service.catalog()["runs"] == []


def test_catalog_accepts_an_aliased_runtime_but_not_redirected_children(isolated, monkeypatch):
    actual = isolated / "real-runs"
    baseline = actual / "baseline"
    baseline.mkdir(parents=True)
    (baseline / "req.json").write_text("{}")
    (baseline / "thread.jsonl").write_text("")
    alias = isolated / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    (actual / "redirect").symlink_to(baseline, target_is_directory=True)
    monkeypatch.setattr(service, "get_runs_dir", lambda: alias)
    row, = service.catalog()["runs"]
    assert row["id"] == "baseline" and row["has_trace"]


def test_project_card_must_match_before_job_creation(isolated):
    from hashlib import sha256

    root = isolated / "baseline"
    root.mkdir()
    (root / "config.json").write_text('{"codes":["AAPL"]}')
    card = root / "run_card.json"
    card.write_text('{"metrics":{"sharpe":1}}')
    digest = service.catalog()["runs"][0]["source_card_sha256"]
    assert digest == sha256(card.read_bytes()).hexdigest()
    request = dict(run_dir=str(root), scenarios=[{"name": "base"}], source_card_sha256=digest)
    state = service.create_job("cost_sensitivity", request)
    assert state["input_hashes"]["source_card_sha256"] == digest
    card.write_text("{}")
    with pytest.raises(ValueError, match="Source report changed"):
        service.create_job("cost_sensitivity", request)
    card.unlink()
    with pytest.raises(ValueError, match="Source report changed"):
        service.create_job("cost_sensitivity", request)


@pytest.mark.parametrize("change", ["queued_card", "running_card", "queued_request", "lost_pins"])
def test_study_refuses_replaced_inputs(isolated, monkeypatch, change):
    from src.research_lab import studies

    source = isolated / "baseline"
    source.mkdir()
    card = source / "run_card.json"
    card.write_text('{"metrics":{"return":1}}')
    state = service.create_job("cost_sensitivity", {"run_dir": str(source), "scenarios": [{"name": "base"}]})
    root = service.job_root(state["id"])
    if change == "queued_card":
        card.write_text("{}")
    elif change in {"queued_request", "lost_pins"}:
        if change == "lost_pins":
            state.pop("input_hashes")
        state["request"]["scenarios"][0]["fee_multiplier"] = 4
        service._write(root / "study.json", state)
    calls = []

    def calculate(*args):
        calls.append(1)
        card.write_text("{}")
        return {"result": 1}

    monkeypatch.setattr(studies, "cost_sensitivity", calculate)
    result = service.execute_job(state["id"])
    assert result["status"] == "failed" and "inputs changed" in result["error"]
    assert bool(calls) == (change == "running_card")
    assert not (root / "report.json").exists()


@pytest.mark.parametrize("changed", ["report", "request", "result", "interrupted"])
def test_changed_evidence_not_returned_by_lab(isolated, monkeypatch, changed):
    import src.factors.audit

    monkeypatch.setattr(src.factors.audit, "audit_factors", lambda ids: {"kind": "factor_audit", "count": 0})
    state = service.run("factor_audit", {})
    identifier = state["id"]
    root = service.job_root(identifier)
    assert service.get_job(identifier)["result"] == state["result"]
    if changed == "request":
        state["request"]["alpha_ids"] = ["changed"]
    elif changed == "result":
        state["result"]["count"] = 1
    else:
        if changed == "interrupted":
            state.update(status="running")
            state.pop("result")
            monkeypatch.setattr(service, "pid_is_running", lambda pid: False)
        (root / "report.json").write_text('{"count":1}')
    service._write(root / "study.json", state)
    with pytest.raises(ValueError, match="changed|disagree"):
        service.get_job(identifier)
    assert "error" in json.loads(ResearchLabTool().execute(action="show", request={"job_id": identifier}))


def test_project_review_can_compare_legacy_report_without_rewriting_it(isolated):
    from hashlib import sha256

    state = service.create_job("factor_audit", {})
    root = service.job_root(state["id"])
    result = {"kind": "factor_audit", "rows": [], "count": 0}
    state.update(status="completed", result=result)
    service._write(root / "study.json", state)
    service._write(root / "report.json", result)
    saved = (root / "study.json").read_bytes()
    digest = sha256((root / "report.json").read_bytes()).hexdigest()
    request = {"job_id": state["id"], "report_sha256": digest}
    tool = ResearchLabTool()
    response = json.loads(tool.execute(action="show", request=request))
    assert response["report_hash_origin"] == "read_time" and response["report_sha256"] == digest
    assert response["evidence_check"] == {"status": "report_only", "checked_files": 0}
    assert (root / "study.json").read_bytes() == saved
    (root / "report.json").write_bytes((root / "report.json").read_bytes() + b" ")
    assert json.loads(tool.execute(action="show", request=request))["status"] == "error"
    assert (root / "study.json").read_bytes() == saved


@pytest.mark.parametrize("kind", ["cost_sensitivity", "walk_forward"])
def test_large_study_preserves_review_metrics_and_digest(isolated, kind):
    from hashlib import sha256

    state = service.create_job("factor_audit", {})
    root = service.job_root(state["id"])
    rows = [{"name": f"cost-{i}", "total_return": i / 100, "run_dir": "x" * 600} for i in range(20)]
    result = ({"kind": kind, "rows": rows} if kind == "cost_sensitivity" else
              {"kind": kind, "oos_total_return": 0.05, "holdout": {"total_return": -0.2, "training": rows}})
    service._write(root / "report.json", result)
    digest = sha256((root / "report.json").read_bytes()).hexdigest()
    state.update(status="completed", result=result, report_sha256=digest, action=kind)
    state.pop("input_hashes")
    service._write(root / "study.json", state)
    raw = ResearchLabTool().execute(action="show", request={"job_id": state["id"], "report_sha256": digest})
    data = json.loads(raw)
    assert len(raw) <= 9000 and data["report_sha256"] == digest
    if kind == "cost_sensitivity":
        assert data["summary"]["scenarios"][-1] == {"name": "cost-19", "total_return": 0.19}
    else:
        assert data["summary"]["oos_total_return"] == 0.05
        assert data["summary"]["holdout"] == {"total_return": -0.2}


def test_review_requires_a_separate_report_and_does_not_trust_stored_checks(isolated):
    state = service.create_job("factor_audit", {})
    root = service.job_root(state["id"])
    state.update(status="completed", result={"kind": "factor_audit"},
                 evidence_check={"status": "verified", "checked_files": 999})
    service._write(root / "study.json", state)
    check = service.review_job(state["id"])["evidence_check"]
    assert check == {"status": "unavailable", "checked_files": 0}
    with pytest.raises(ValueError, match="mismatch"):
        service.review_job(state["id"], "8" * 64)


def test_source_digest_in_archived_report_survives_job_metadata_replacement(isolated, monkeypatch):
    from hashlib import sha256
    from src.research_lab import studies

    source = isolated / "backtest"
    source.mkdir()
    card = source / "run_card.json"
    card.write_bytes(b'{"artifacts":[]}')
    digest = sha256(card.read_bytes()).hexdigest()

    def calculate(request, root, progress):
        assert request.source_card_sha256 == digest
        return {"kind": "cost_sensitivity", "rows": []}

    monkeypatch.setattr(studies, "cost_sensitivity", calculate)
    state = service.run("cost_sensitivity", {"run_dir": str(source), "scenarios": [{"name": "base"}]})
    assert state["result"]["source_card_sha256"] == digest
    assert service.review_job(state["id"])["source_check"] == {"status": "verified", "checked_files": 1}
    card.write_bytes(b'{"artifacts":[]} ')
    state["input_hashes"]["source_card_sha256"] = sha256(card.read_bytes()).hexdigest()
    state["source_check"] = {"status": "verified", "checked_files": 999}
    service._write(service.job_root(state["id"]) / "study.json", state)
    assert service.review_job(state["id"])["source_check"] == {"status": "unavailable", "checked_files": 0}
    with pytest.raises(ValueError, match="Source backtest"):
        service.review_job(state["id"], state["report_sha256"])


def test_replay_inputs_recheck_without_a_backtest_card(isolated):
    from evals.harness.suite import list_cases
    from src.session.store import SessionStore

    case = next(c for c in list_cases() if c["id"] == "research.no_trades.v1")
    source = isolated / "saved"
    (source / "artifacts").mkdir(parents=True)
    trace = SessionStore(base_dir=isolated).thread_log("replay-session")
    trace.append("turn_start", "original", prompt=case["prompt"])
    trace.append("turn_end", "original", status="completed")
    request = {"prompt": case["prompt"], "context": {"turn_id": "original"}}
    (source / "req.json").write_text(json.dumps(request))
    measurement = source / "artifacts/task_result.json"
    original = '{"trade_count":0,"win_rate":null}'
    measurement.write_text(original)
    payload = {"run_dir": str(source), "trace_dir": str(isolated / "replay-session")}
    state = service.run("replay", payload)
    assert state["status"] == "completed", state.get("error")
    ident = state["id"]
    pinned = state["report_sha256"]
    trace.append("turn_start", "later", prompt="Another question")
    assert service.review_job(ident, pinned)["source_check"]["status"] == "verified"
    queued = service.create_job("replay", payload)
    measurement.write_text('{"trade_count":1,"win_rate":null}')
    assert service.review_job(ident)["source_check"]["status"] == "unavailable"
    with pytest.raises(ValueError):
        service.review_job(ident, pinned)
    assert service.execute_job(queued["id"])["status"] == "failed"
    measurement.write_text(original)
    assert service.review_job(ident)["source_check"]["status"] == "verified"
    (source / "state.json").write_text('{"status":"success"}')
    assert service.review_job(ident)["source_check"]["status"] == "unavailable"
    (source / "state.json").unlink()
    trace.append("tool_result", "original", tool_call_id="c1", name="test", content="changed", status="ok")
    assert service.review_job(ident)["source_check"]["status"] == "unavailable"


def test_replay_checks_case_contract_and_rejects_unreadable_input(isolated, monkeypatch):
    from evals.harness import suite

    key = "research.no_trades.v1"
    case = isolated / "contract.json"
    original = suite.case_paths()[key].read_bytes()
    case.write_bytes(original)
    monkeypatch.setattr(suite, "case_paths", lambda: {key: case})
    source = isolated / "saved"
    source.mkdir()
    payload = {"run_dir": str(source), "case_ids": [key]}
    state = service.run("replay", payload)
    assert service.review_job(state["id"])["source_check"] == {"status": "verified", "checked_files": 1}
    case.write_bytes(original + b"\n")
    assert service.review_job(state["id"])["source_check"]["status"] == "unavailable"
    case.write_bytes(original)
    (source / "thread.jsonl").write_text("invalid trace")
    invalid = service.run("replay", payload)
    assert invalid["status"] == "completed"
    assert service.review_job(invalid["id"])["source_check"]["status"] == "unavailable"


def test_lab_worker_limit_includes_input_verification(isolated, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    entered, release = [Event(), Event()], Event()
    def checking(action, request):
        entered[request["index"]].set()
        assert release.wait(10)
        raise ValueError("Missing run")

    monkeypatch.setattr(service, "create_job", checking)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        def submit(index):
            return client.post("/api/research-lab/jobs", json={"action": "replay", "request": {"index": index}})
        tasks = [pool.submit(submit, index) for index in range(2)]
        try:
            assert all(event.wait(5) for event in entered)
            assert submit(2).status_code == 429
        finally:
            release.set()
        assert all(task.result().status_code == 422 for task in tasks)


@pytest.mark.parametrize("filename", ["base.py", "registry.py", "warmup_contracts.json", "audit.py"])
def test_factor_inputs_pinned_before_worker_and_rechecked_on_review(isolated, monkeypatch, filename):
    from src.research_lab import provenance

    payload = {"alpha_ids": ["alpha101_001", "alpha101_001"]}
    queued = service.create_job("factor_audit", payload)
    completed = service.run("factor_audit", payload)
    assert completed["status"] == "completed"
    assert queued["input_hashes"] == completed["input_hashes"]
    assert queued["input_hashes"]["audit_files"] == 5
    original = provenance._file
    replacement = isolated / filename
    replacement.write_text("changed", encoding="utf-8")
    monkeypatch.setattr(provenance, "_file", lambda root, name: replacement if name == filename else original(root, name))
    assert service.execute_job(queued["id"])["status"] == "failed"
    assert service.review_job(completed["id"])["source_check"]["status"] == "unavailable"
    with pytest.raises(ValueError, match="Factor audit inputs"):
        service.review_job(completed["id"], completed["report_sha256"])


def test_old_factor_audit_keeps_report_only_baseline(isolated):
    state = service.create_job("factor_audit", {"alpha_ids": ["alpha101_001"]})
    root = service.job_root(state["id"])
    result = {"kind": "factor_audit", "rows": [], "count": 0}
    state["input_hashes"] = {"request_sha256": state["input_hashes"]["request_sha256"]}
    state.update(status="completed", result=result)
    service._write(root / "study.json", state)
    service._write(root / "report.json", result)
    reviewed = service.review_job(state["id"])
    assert "source_check" not in reviewed
    assert reviewed["evidence_check"]["status"] == "report_only"


def test_comparison_accounts_keep_trial_order_and_reject_aliases(isolated, monkeypatch):
    from hashlib import sha256

    from src.config import paths
    from src.research_lab import execution
    from src.research_lab.provenance import checked_inputs

    monkeypatch.setattr(paths, "get_runs_dir", lambda: isolated)
    monkeypatch.setattr(execution, "get_runs_dir", lambda: isolated)
    accounts = []
    for name in ("primary", "second", "third"):
        folder = isolated / name
        folder.mkdir()
        raw = json.dumps({"name": name, "artifacts": []}).encode()
        (folder / "run_card.json").write_bytes(raw)
        accounts.append({"run_id": name, "report_sha256": sha256(raw).hexdigest()})
    primary = isolated / "primary"
    others = accounts[1:]
    pins = ["a" * 64, *(ref["report_sha256"] for ref in others)]
    state = {
        "action": "cost_sensitivity",
        "request": {"reporting": {"base": "USD", "rates": {}, "accounts": others}, "scenarios": [{}]},
        "result": {
            "kind": "cost_sensitivity",
            "rows": [{"consolidated": {"account_pins": pins}}],
            "trial_evidence": {"cost-0": {"card_sha256": pins[0]}},
        },
    }
    assert checked_inputs(state, primary)[1] == 2
    others.reverse()
    with pytest.raises(ValueError, match="differ from the cost trial"):
        checked_inputs(state, primary)
    others.reverse()
    others[0] = accounts[0]
    with pytest.raises(ValueError, match="same account twice"):
        checked_inputs(state, primary)
    (isolated / "alias").symlink_to(isolated / "second", target_is_directory=True)
    others[0] = dict(accounts[1], run_id="alias")
    with pytest.raises(ValueError, match="Redirected comparison"):
        checked_inputs(state, primary)


def test_account_pages_keep_whole_csv_rows_and_resume_without_gaps(monkeypatch):
    import csv
    import io

    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["instant", "fills"])
    rows = [[str(i), json.dumps([{"symbol": "AAPL.US", "qty": i}])] for i in range(420)]
    writer.writerows(rows)
    monkeypatch.setattr(service, "consolidated_csv", lambda *_: stream.getvalue().encode())
    actual = []
    request = dict(job_id="portfolio", report_sha256="a" * 64, accounts_csv=1)
    for _ in range(10):
        raw = ResearchLabTool().execute(action="show", request=request)
        assert len(raw) < 9000
        page = json.loads(raw)
        assert page["columns"] == ["instant", "fills"]
        actual.extend(page["rows"])
        if "next_offset" not in page:
            break
        assert page["next_offset"] == len(actual)
        request["offset"] = page["next_offset"]
    assert 0 < request["offset"] < len(rows)
    assert actual == rows


def test_delayed_worker_rechecks_job_after_claim(isolated, monkeypatch):
    import src.factors.audit

    job = service.create_job("factor_audit", {})
    calls = []

    def audit(ids):
        calls.append(ids)
        return {"kind": "factor_audit", "count": len(calls)}

    monkeypatch.setattr(src.factors.audit, "audit_factors", audit)
    real_open = service.os.open
    winner = []

    def delayed_claim(path, *args, **kwargs):
        if Path(path).name == "execution.lock" and not winner:
            with monkeypatch.context() as other:
                patch_module_os(other, service, open=real_open)
                assert os.open is real_open
                winner.append(service.execute_job(job["id"]))
            assert service.os.open is delayed_claim
        return real_open(path, *args, **kwargs)

    patch_module_os(monkeypatch, service, open=delayed_claim)
    result = service.execute_job(job["id"])
    assert len(calls) == 1
    assert result == winner[0] == service.get_job(job["id"])
    assert os.open is real_open
    assert not (service.job_root(job["id"]) / "execution.lock").exists()


@pytest.mark.parametrize("failure", ["running", "report", "completed"])
def test_worker_write_error_reaches_terminal_state_while_host_lives(isolated, monkeypatch, failure):
    import src.factors.audit

    monkeypatch.setattr(src.factors.audit, "audit_factors", lambda ids: {"kind": "factor_audit", "count": 7})
    job = service.create_job("factor_audit", {})
    write = service._write
    failed = []

    def fail_once(path, payload):
        phase = "report" if path.name == "report.json" else payload["status"]
        if phase == failure and not failed:
            failed.append(phase)
            raise OSError("fixture-private-path")
        write(path, payload)

    monkeypatch.setattr(service, "_write", fail_once)
    result = service.execute_job(job["id"])
    assert failed == [failure]
    assert "fixture-private-path" not in str(result)
    assert result["status"] == ("completed" if failure == "completed" else "failed")
    assert service.get_job(job["id"]) == result
    assert not (service.job_root(job["id"]) / "execution.lock").exists()
    if failure == "completed":
        assert service.review_job(job["id"])["result"]["count"] == 7


@pytest.mark.parametrize("phase", ["pending", "report", "completed"])
def test_storage_recovery_with_live_host_does_not_repeat_study(isolated, monkeypatch, phase):
    import src.factors.audit

    calls = []

    def audit(ids):
        calls.append(ids)
        return {"kind": "factor_audit", "count": 7}

    monkeypatch.setattr(src.factors.audit, "audit_factors", audit)
    job = service.create_job("factor_audit", {})
    write = service._write
    offline = False

    def fail_storage(path, payload):
        nonlocal offline
        if phase == "pending" or (phase == "report" and path.name == "report.json") or payload.get("status") == phase:
            offline = True
        if offline:
            raise OSError("unavailable")
        write(path, payload)

    with monkeypatch.context() as worker:
        worker.setattr(service, "_write", fail_storage)
        with pytest.raises(OSError):
            service.execute_job(job["id"])
    assert service.pid_is_running(job["owner_pid"])
    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    with TestClient(app) as client:
        response = client.get(f"/api/research-lab/jobs/{job['id']}")
        assert response.status_code == 200
        expected = "completed" if phase == "completed" else "failed"
        assert response.json()["status"] == expected
    assert service.execute_job(job["id"])["status"] == expected
    assert len(calls) == (0 if phase == "pending" else 1)


def test_interrupted_poll_rechecks_identity_before_recovery(isolated, monkeypatch):
    state = service.create_job("factor_audit", {"alpha_ids": ["alpha101_001"]})
    path = service.job_root(state["id"]) / "study.json"
    replacement = {**state, "id": "b" * 32}

    def replace_while_polling(pid):
        service._write(path, replacement)
        return False

    monkeypatch.setattr(service, "pid_is_running", replace_while_polling)
    with pytest.raises(ValueError, match="identifier"):
        service.get_job(state["id"])
    assert json.loads(path.read_bytes()) == replacement


@pytest.mark.parametrize("invalid", [[], {"owner_pid": True}, {"status": "unknown"}, {"status": "running", "owner_pid": 0}])
def test_malformed_lab_state_is_not_recovered(isolated, invalid, monkeypatch):
    state = service.create_job("factor_audit", {"alpha_ids": ["alpha101_001"]})
    path = service.job_root(state["id"]) / "study.json"
    malformed = {**state, **invalid} if isinstance(invalid, dict) else invalid
    service._write(path, malformed)
    monkeypatch.setattr(service, "pid_is_running", lambda pid: pytest.fail("invalid owner probed"))
    with pytest.raises(ValueError):
        service.get_job(state["id"])
    assert json.loads(path.read_bytes()) == malformed


def test_claim_releases_lock_if_job_was_replaced(isolated, monkeypatch):
    state = service.create_job("factor_audit", {"alpha_ids": ["alpha101_001"]})
    root = service.job_root(state["id"])
    original_open = service.os.open
    replacement = dict(state, id="c" * 32)

    def replace_during_claim(path, *args, **kwargs):
        if Path(path).name == "execution.lock":
            service._write(root / "study.json", replacement)
        return original_open(path, *args, **kwargs)

    patch_module_os(monkeypatch, service, open=replace_during_claim)
    with pytest.raises(ValueError, match="identifier"):
        service.execute_job(state["id"])
    assert os.open is original_open
    assert json.loads((root / "study.json").read_bytes()) == replacement
    assert not (root / "execution.lock").exists()
    assert not (root / "report.json").exists()
    assert not (root / "execution.interrupted").exists()


@pytest.mark.parametrize("name", [
    "config.json", "code/signal_engine.py", "artifacts/ohlcv_AAPL.US.csv", "req.json", "thread.jsonl",
])
def test_catalog_skips_redirected_run_without_losing_other_inputs(isolated, name):
    valid = isolated / "good"
    valid.mkdir()
    (valid / "req.json").write_text("{}")
    candidate = isolated / "candidate"
    (candidate / "code").mkdir(parents=True)
    (candidate / "artifacts").mkdir()
    (candidate / "config.json").write_text('{"codes":["AAPL.US"]}')
    (candidate / "run_card.json").write_text("{}")
    redirect = candidate / name
    if not redirect.exists():
        redirect.write_text("{}")
    assert len(service.catalog()["runs"]) == 2
    copy = candidate / "copy"
    redirect.rename(copy)
    redirect.symlink_to(copy)
    assert [row["id"] for row in service.catalog()["runs"]] == ["good"]
    redirect.unlink()
    redirect.symlink_to(redirect)
    assert [row["id"] for row in service.catalog()["runs"]] == ["good"]


@pytest.mark.parametrize("name", ["study.json", "report.json"])
def test_ambiguous_lab_archive_is_not_review_evidence(isolated, name):
    from hashlib import sha256

    state = service.create_job("factor_audit", {})
    root = service.job_root(state["id"])
    report = {"kind": "factor_audit", "rows": [], "count": 0}
    state.update(status="completed", result=report)
    service._write(root / "study.json", state)
    service._write(root / "report.json", report)
    assert service.archived_study(root)
    path = root / name
    data = path.read_text()
    field = '"status": "failed",' if name == "study.json" else '"count": 999,'
    path.write_text("{" + field + data[1:])
    digest = sha256((root / "report.json").read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        service.archived_study(root)
    reply = ResearchLabTool().execute(action="show", request={"job_id": state["id"], "report_sha256": digest})
    assert json.loads(reply)["status"] == "error"
    path.write_text(data)
    assert service.archived_study(root)


def test_verified_child_link_stays_bound_to_its_own_card(isolated, monkeypatch):
    from hashlib import sha256
    from src.research_lab import studies

    child = isolated / "turn" / "ema_full"
    child.mkdir(parents=True)
    (child.parent / "run_card.json").write_bytes(b'{"artifacts":[]} ')
    card = child / "run_card.json"
    (child / "artifacts").mkdir()
    content = b"2025-01-02,100"
    (child / "artifacts" / "equity.csv").write_bytes(content)
    card.write_text(json.dumps({"artifacts": [{"path": "artifacts/equity.csv", "sha256": sha256(content).hexdigest()}]}))
    pin = sha256(card.read_bytes()).hexdigest()
    monkeypatch.setattr(studies, "cost_sensitivity", lambda *a: {"kind": "cost_sensitivity", "rows": []})
    state = service.run("cost_sensitivity", {"run_dir": str(child), "scenarios": [{"name": "base"}]})
    from src.reports.backtest import version
    assert service.review_job(state["id"])["source_check"]["variant"] == {
        "version": version(child, variant=child.name)[0],
        "run": "turn", "name": "ema_full", "sha256": pin,
    }
    card.write_bytes((child.parent / "run_card.json").read_bytes())
    assert service.review_job(state["id"])["source_check"] == {"status": "unavailable", "checked_files": 0}
