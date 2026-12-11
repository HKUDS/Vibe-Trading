"""Regressions for the runtime audit using the file-backed Desk and offline clients."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from src.desk import runner
from src.desk.budget import BudgetPool
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation, ArtifactRef, EvidenceKind, EvidenceProjection, UsageRecord
from src.desk.ledger import FileEvidenceLedger, evidence_content_hash
from src.desk.nodes import CitedText
from src.swarm.models import RunStatus

from .test_e2e import AS_OF, DEFERRED, EQUITY, _records, _response, _run, _setup
from .test_e2e import isolated as isolated
from .test_e2e import registry as registry
from .test_model_client import _definition
from .test_refetch import _open, _request, _settle


@pytest.mark.parametrize(("text", "value", "unit"), [
    ("Close: $42.50, target: $98.70.", 42.499, "USD"),
    ("Close: $42.50.", {"open": 42.50, "close": 55.0}, "USD"),
    ("Revenue: 500.", {"row_count": 500, "revenue": 100}, None),
    ("Revenue: €42.50.", 42.5, "USD"),
    ("Return amount: $4.13.", 4.13, "percent"),
    ("Yield: 4.13 bps.", 4.13, "percent"),
    ("Loss was ($42.50).", 42.5, "USD"),
    ("Loss was -$0.00.", 0.004, "USD"),
    ("Flow: $2m.", 2, "USD"),
    ("Flow: $2K.", 2500, "USD"),
])
def test_report_rejects_unsupported_figures(text, value, unit):
    """Each displayed amount must match the cited value, field, unit and precision."""
    records = _records(("metric", "DEMO", "value", value, unit), {"report"})
    projection = EvidenceProjection(snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=records)
    citations = runner._ReportCitations(projection, runner._report_labels("en"))
    if isinstance(value, dict):
        refs = ("close",) if "close" in value else ("revenue",)
    else:
        refs = ("value", "value") if "target:" in text else ("value",)
    suffix = "\n".join(f"ref: metric::{field}" for field in refs)
    output = runner._checked(CitedText(text=f"{text}\n{suffix}", evidence_ids=("metric",)), projection)
    assert output.segments[0].unverified
    assert "**Unverified**" in citations.render(output)


@pytest.mark.parametrize("text", [
    "There were 2025 customers.", "Volume was 20251210 shares.", "The observed rate was 09/14.",
    "Errors reached 2025-99-99.", "On 2026-12-10T09:21:32+00:00 revenue was $999.", "```text\nRevenue is 999 billion USD.\n```",
    "发布时间 2026-12-11 10:21:34，收益率为 5%。", "2026-12-11 10:21:34.5%",
    "2026-12-11 10:21:34:999", "2026-12-11 10:21:34.5 bps", "2026-12-11 10:21:34.5 USD",
])
def test_structure_cannot_hide_measurement(text):
    """Mark figures that resemble dates or appear in prose fences."""
    projection = EvidenceProjection(snapshot_id="", version=0, as_of=AS_OF, projection_hash="", records=())
    assert runner._checked(CitedText(text=text), projection).segments[0].unverified


def test_report_verifies_scientific_notation_with_a_timestamp():
    """Treat the timestamp as structure and verify the displayed exponent as one figure."""
    text = "发布时间 2026-12-11 10:21:34；implied_volatility 为 1.0000000000000003e-05。"
    entry = {"implied_volatility": 1.0000000000000003e-05}
    records = _records(("option", "DEMO", "options", {"data": [entry]}, None), {"report"})
    projection = EvidenceProjection(snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=records)
    citations = runner._ReportCitations(projection, runner._report_labels("en"))
    assert CitedText(text="发布时间 2026-12-11 10:21:34。").checked(set())
    ref = "\nref: option::data[0].implied_volatility"
    assert "Unverified" not in citations.render(runner._checked(
        CitedText(text=text + ref, evidence_ids=("option",)), projection,
    ))
    changed = text.replace("e-05", "e-04")
    assert "**Unverified**" in citations.render(runner._checked(
        CitedText(text=changed + ref, evidence_ids=("option",)), projection,
    ))


def test_backtest_metrics_cannot_be_swapped():
    """Bind each displayed measure to its corresponding executed field."""
    (record,) = _records(("test", "DEMO", "backtest", {"annual_return": 0.05, "max_drawdown": 0.20, "sharpe": 2.05}, None), {"report"})
    record = replace(record, kind=EvidenceKind.COMPUTATION, source="backtest", execution_receipt=ArtifactRef(
        node_id="role", port="execution_receipt", locator="receipt.json", schema="compute_receipt/v1",
        revision=1, content_hash="fixture",
    ))
    projection = EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=(record,),
    )
    refs = "\nref: test::annual_return\nref: test::max_drawdown"
    correct = CitedText(text="Backtest CAGR was 5% and max drawdown was 20%." + refs, evidence_ids=("test",))
    assert not runner._checked(correct, projection).segments[0].unverified
    with pytest.raises(ValueError, match="Backtest numbers"):
        runner._checked(CitedText(text="Backtest CAGR was 20% and max drawdown was 5%.", evidence_ids=("test",)), projection)

    checks = runner._SegmentValidation(degrade=True, backtest_label="Backtest not executed")
    mixed = runner._checked(
        CitedText(text="Backtest CAGR was 5% and max drawdown was 17%.", evidence_ids=("test",)),
        projection, checks=checks, location="outputs.report_md",
    ).segments[0]
    assert mixed.unverified is True
    assert "CAGR was 5%" in mixed.text
    assert "17%" not in mixed.text
    assert "**Backtest not executed**" in mixed.text
    assert mixed.evidence_ids == ("test",)

    heading = "## Backtest\n\n| CAGR | max drawdown | Sharpe |\n| --- | --- | --- |\n"
    correct_table = CitedText(text=heading + "| 5% | 20% | 2.05 |" + refs + "\nref: test::sharpe",
                              evidence_ids=("test",))
    assert not runner._checked(correct_table, projection).segments[0].unverified
    with pytest.raises(ValueError, match="Backtest numbers"):
        runner._checked(CitedText(text=heading + "| 20% | 5% | 2.05 |", evidence_ids=("test",)), projection)
    with pytest.raises(ValueError, match="Backtest numbers"):
        runner._checked(CitedText(text=heading + "| 0.05% | 0.20% | 2.05 |", evidence_ids=("test",)), projection)
    with pytest.raises(ValueError, match="Backtest numbers"):
        runner._checked(CitedText(text="Backtest Sharpe: 205%.", evidence_ids=("test",)), projection)


@pytest.mark.parametrize("text", ["Drawdown was 20%.", "回撤为 20%。", "Sortino was 1.2."])
def test_standalone_backtest_metric_requires_a_receipt(text):
    """An explicit score or target cannot excuse a stand-alone backtest metric."""
    projection = EvidenceProjection(snapshot_id="", version=0, as_of=AS_OF, projection_hash="", records=())
    payload = {"text": text, "evidence_ids": [], "role": "proposed",
               "proposed_values": [{"value": 20 if "%" in text else 1.2, "kind": "target"}]}
    with pytest.raises(ValueError, match="Backtest numbers"):
        runner._checked(CitedText.from_payload(payload), projection)


def test_refetch_refuses_conflicting_replay(tmp_path):
    """A replay cannot bypass authorization or change the selector."""
    calls = []

    def fetch(request, tools):
        calls.append(request)
        return ()

    ledger, controller = _open(tmp_path, fetch)
    ledger.publish((), parent_snapshot_id=None)
    assert _settle(controller, _request()).status == "done"
    bad = controller.submit(_request(port="unauthorized", subjects=("OTHER",)))
    assert bad.status == "refused" and bad.snapshot_id is None
    assert len(calls) == 1


def test_forged_computation_is_not_visible(tmp_path):
    """A future parentless result cannot establish a history with a fake receipt."""
    ledger = FileEvidenceLedger(tmp_path / "desk", as_of=AS_OF, node_grants={"report": True})
    (record,) = _records(("computed", "DEMO", "value", 47, None), {"report"})
    record = replace(
        record, kind=EvidenceKind.COMPUTATION, observed_at=AS_OF + timedelta(days=1), available_at=AS_OF + timedelta(days=1),
        execution_receipt=ArtifactRef(node_id="report", port="execution_receipt", locator="nonexistent.json",
                                     schema="compute_receipt/v1", revision=1, snapshot_id="unknown", content_hash="fake"),
    )
    snapshot = ledger.publish((replace(record, content_hash=evidence_content_hash(record)),), parent_snapshot_id=None)
    assert ledger.project(snapshot.snapshot_id, node_id="report").records == ()


def test_overrun_preserves_later_holds():
    """Keep actual spend and preserve the allocations of the following node and report."""
    profile = replace(DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=100), report_reserve=Allocation(tokens=20))
    limits = {node: Allocation(tokens=tokens) for node, tokens in (("early", 40), ("next", 40), ("report", 20))}
    pool = BudgetPool(profile, node_limits=limits, node_kinds={"report": runner.NodeKind.REPORT})
    assert pool.reserve("early", limits["early"], reservation_id="early")
    pool.settle(UsageRecord(reservation_id="early", node_id="early", used=Allocation(tokens=81)))
    assert pool.summary().total.actual.tokens == 81
    assert pool.reserve("next", limits["next"], reservation_id="next")
    assert pool.reserve("report", limits["report"], reservation_id="report", for_report=True)


def test_recovered_collection_agrees_with_report(isolated, registry):
    """Replace the collection gap once a downstream refetch recovers the need."""
    definition, scripts = _setup(EQUITY, isolated)
    initial = scripts.initial

    def initial_with_missing_candidate(need, *args):
        return () if need.data_surface == DEFERRED else initial(need, *args)

    scripts.initial = initial_with_missing_candidate
    run = _run(definition, scripts, registry)
    assert len(scripts.late_calls) == 1
    assert run.status is RunStatus.completed and not run.report_is_partial
    assert "**Status: complete**" in run.final_report
    assert run.tasks[0].status.value == "completed" and run.tasks[0].error is None
    artifact = json.loads((isolated.run_dir(run.id) / "desk/nodes/collect.json").read_text())
    assert artifact["result"]["status"] == "complete" and not artifact["result"]["gaps"]


@pytest.mark.parametrize("channel", ["indexed", "file"])
def test_report_completion_closes_cancellation(isolated, registry, channel):
    """The report completion event occurs after the cancellation boundary."""
    from src.swarm.runtime import cancel_indexed_run

    definition, scripts = _setup(EQUITY, isolated)
    accepted = []

    def cancel(event):
        if event.type == "task_completed" and event.task_id == "report":
            (stored,) = isolated.list_runs()
            submit = cancel_indexed_run if channel == "indexed" else isolated.request_cancel
            accepted.append((submit(stored.id), stored.status))

    run = _run(definition, scripts, registry, live_callback=cancel)
    assert accepted == [(False, RunStatus.completed)] and run.status is RunStatus.completed


def test_accounting_write_failure_leaves_a_terminal_run(isolated, registry, monkeypatch):
    """Preserve the Markdown and expose an error if its accounting appendage cannot be written."""
    definition, scripts = _setup(EQUITY, isolated)
    write = runner._atomic_write_json

    def broken(path, value):
        if Path(path).name == "budget.summary.json":
            raise OSError("accounting test")
        write(path, value)

    monkeypatch.setattr(runner, "_atomic_write_json", broken)
    run = _run(definition, scripts, registry)
    assert isolated.load_run(run.id).status is RunStatus.failed
    assert (isolated.run_dir(run.id) / "report.md").is_file()
    assert "accounting" in (isolated.run_dir(run.id) / "events.jsonl").read_text()


def test_unknown_report_locale_uses_english():
    """Use the configured fallback for an unknown well-formed language tag."""
    assert runner._report_language("zz-NOW-IGNORE-POLICY") == "en"


@pytest.mark.parametrize("case", ["cutoff", "snapshot", "missing-port"])
def test_research_runtime_boundaries(isolated, registry, case):
    """Exercise the collector, response acceptance and artifact publication on a real graph."""
    definition = replace(_definition(None), as_of=AS_OF)
    (batch,) = _records(("panel", "DEMO", "price", {"rows": [
        {"as_of": (AS_OF - timedelta(days=1)).isoformat(), "close": 17},
        {"as_of": (AS_OF + timedelta(days=1)).isoformat(), "close": 8798},
        {"as_of": (AS_OF - timedelta(days=2)).isoformat(), "available_at": (AS_OF + timedelta(days=1)).isoformat(),
         "close": 7687},
    ]}, None), {"macro", "report"})
    prompts = []

    class Script:
        def estimate(self, request):
            return Allocation(tokens=10, requests=1)

        def complete(self, request):
            prompts.append(request.prompt)
            outputs = {port.name: CitedText(text="Evidence reviewed.") for port in request.node.outputs}
            if request.node.node_id == "macro":
                if case == "missing-port":
                    outputs = {"market_transmission": outputs["market_transmission"]}
                if case == "snapshot":
                    (run,) = isolated.list_runs()
                    ledger = FileEvidenceLedger(
                        isolated.run_dir(run.id) / "desk", as_of=AS_OF, node_grants={"macro": True, "report": True},
                    )
                    ledger.publish(
                        _records(("only-later", "DEMO", "price", 47, "USD"), {"macro", "report"}),
                        parent_snapshot_id=request.projection.snapshot_id,
                    )
                    outputs["market_transmission"] = CitedText(text="Price was 47 USD.", evidence_ids=("only-later",))
            return _response(outputs)

    run = runner.run_desk(
        definition, variables={}, store=isolated, registry=registry, initial_fetch=lambda *_: (batch,),
        refetch_fetch=lambda *_: (), model_client=Script(),
    )
    if case == "cutoff":
        assert any('"close":17' in prompt for prompt in prompts)
        assert all("8798" not in prompt and "7687" not in prompt for prompt in prompts)
    else:
        assert run.status is RunStatus.failed and run.report_is_partial
        if case == "missing-port":
            assert "macro_regime" in run.final_report
        else:
            artifact = json.loads((isolated.run_dir(run.id) / "desk/nodes/macro.json").read_text())
            assert not artifact["outputs"]


def test_refetch_cooldown_is_published_as_failure(tmp_path):
    """Keep the gateway's reason and retry delay in the persistent ticket."""
    def fetch(request, tools):
        (record,) = _records(("cooldown", "DEMO", "market", {
            "error": "Data gateway is cooling down", "retry_after_seconds": 15,
        }, None), {"role"})
        record = replace(record, kind=EvidenceKind.FAILURE, observed_at=None, available_at=None)
        return (replace(record, content_hash=evidence_content_hash(record)),)

    ledger, controller = _open(tmp_path, fetch)
    ledger.publish((), parent_snapshot_id=None)
    ticket = _settle(controller, _request())
    assert ticket.status == "failed"
    assert ticket.reason == "Data gateway is cooling down (retry after 15s)"
    assert ticket.snapshot_id
    assert "cooldown" in ledger.get_snapshot(ticket.snapshot_id).evidence_ids


def test_debate_budget_rejection_keeps_one_completed_seat(isolated, registry):
    """A refused seat has an explicit budget reason alongside the valid opening."""
    from .test_e2e import COMMITTEE

    definition, scripts = _setup(COMMITTEE, isolated)
    debate = next(node for node in definition.nodes if node.kind is runner.NodeKind.DEBATE)
    definition = replace(definition, nodes=tuple(
        replace(node, parameters=replace(node.parameters, rounds=1), budget_override=Allocation(requests=1))
        if node == debate else node for node in definition.nodes
    ))
    complete = scripts.complete

    def one_seat(request):
        if request.side is not None:
            claim = runner.Claim(
                claim_id=request.side.value, side=request.side, text="Evidence reviewed.",
                evidence_ids=("fixture-close",), reversal_condition="Reassess on new evidence.",
            )
            return _response(speech=runner.DebateSpeech(claims=(claim,)))
        return complete(request)

    scripts.complete = one_seat
    run = _run(definition, scripts, registry)
    artifact = json.loads((isolated.run_dir(run.id) / f"desk/nodes/{debate.node_id}.json").read_text())
    assert len(artifact["debate"]["rounds"][0]["claims"]) == 1
    (issue,) = artifact["debate"]["unresolved"]
    assert issue["reason"] == "round 1: speech budget exhausted"


def test_report_measurements_follow_observation_subject_and_date():
    """Use the cited symbol and row date to disambiguate repeated fields."""
    records = _records(("metric", "DEMO", "close", {
        "DEMO.US": [{"trade_date": "2026-12-09", "close": 42.50}, {"trade_date": "2026-12-10", "close": 44}],
        "OTHER.US": [{"trade_date": "2026-12-10", "close": 42.50}],
    }, "USD"), {"report"})
    projection = EvidenceProjection(snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=records)
    citations = runner._ReportCitations(projection, runner._report_labels("en"))
    for text, field, verified in (
        ("DEMO.US on 2026-12-09 closed at $42.50.", '["DEMO.US"][0].close', True),
        ("DEMO.US on 2026-12-10 closed at $42.50.", '["DEMO.US"][0].close', False),
        ("DEMO.US closed at $42.50 on 2026-12-10.", '["OTHER.US"][0].close', False),
        ("OTHER.US closed at $42.50 on 2026-12-10.", '["OTHER.US"][0].close', True),
    ):
        checked = runner._checked(CitedText(text=f"{text}\nref: metric::{field}", evidence_ids=("metric",)), projection)
        assert checked.segments[0].unverified is not verified
        assert ("**Unverified**" in citations.render(checked)) is not verified


def test_model_overrun_ends_role_with_gap_and_runs_report(isolated, registry):
    """A known unfunded role submission cannot consume the report's reservation."""
    definition = _definition(Allocation(tokens=40))
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=60), report_reserve=Allocation(tokens=20),
        report=Allocation(tokens=20),
    )
    attempted = []

    class Script:
        def estimate(self, request):
            return Allocation(tokens=40 if request.node.node_id == "macro" else 20, requests=1)

        def complete(self, request):
            attempted.append(request.node.node_id)
            return replace(_response({port.name: CitedText(text="Evidence reviewed.") for port in request.node.outputs}),
                           used=Allocation(tokens=81 if request.node.node_id == "macro" else 19, requests=1))

    run = runner.run_desk(
        definition, variables={}, store=isolated, registry=registry, initial_fetch=lambda *_: (),
        refetch_fetch=lambda *_: (), model_client=Script(), profile=profile,
    )
    assert attempted == ["macro", "report"]
    assert "Actual model usage exceeded available node and shared capacity" in run.final_report
    budget = json.loads((isolated.run_dir(run.id) / "desk/budget.summary.json").read_text())
    assert budget["total"]["actual"]["tokens"] == 100
    (unfunded,) = budget["unfunded"].values()
    assert unfunded["tokens"] == 41


def test_classic_completion_event_reads_store_cancellation(isolated, registry, monkeypatch):
    """Publish the status Store committed when an external process cancels first."""
    import os
    import subprocess
    import sys
    from threading import Event

    from src.swarm.models import SwarmRun
    from src.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    run = SwarmRun(id="classic-terminal-race", preset_name="test", created_at=AS_OF.isoformat())
    isolated.create_run(run)
    persist = isolated.update_run

    def cancel_then_commit(candidate):
        if candidate.status is RunStatus.completed:
            result = subprocess.run([
                sys.executable, "-c",
                "from pathlib import Path; import sys; from src.swarm.store import SwarmStore; "
                "print(SwarmStore(Path(sys.argv[1])).request_cancel(sys.argv[2]))",
                str(isolated.base_dir), run.id,
            ], check=True, text=True, capture_output=True, timeout=10, env={**os.environ, "PYTHONPATH": "agent"})
            assert result.stdout.strip() == "True"
        return persist(candidate)

    monkeypatch.setattr(isolated, "update_run", cancel_then_commit)
    runtime._execute_run(run, Event())
    stored = isolated.load_run(run.id)
    assert stored.status is run.status is RunStatus.cancelled
    event = isolated.read_events(run.id)[-1]
    assert event.type == "run_completed"
    assert event.data == {"status": stored.status.value, "report_is_partial": True, "final_report": stored.final_report}
