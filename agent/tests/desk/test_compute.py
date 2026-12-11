"""Verify scoped execution, actual backtest artifacts and report grounding."""

from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.desk.compute import _execute, _freeze_observations
from src.desk.contracts import Allocation, ArtifactRef, EvidenceKind, EvidenceProjection, EvidenceRecord
from src.desk.definitions import load_definition
from src.desk.ledger import FileEvidenceLedger, evidence_content_hash
from src.desk.nodes import CitedSegment, CitedText, ModelResponse
from src.desk.runner import _checked, run_desk
from src.product.tool_policy import ToolPolicy
from src.swarm.models import RunStatus
from src.tools.backtest_tool import BacktestTool
from src.tools.market_data_tool import MarketDataTool
from src.tools.quantlib_tool import QuantlibCallTool
from src.tools.write_file_tool import WriteFileTool

from .test_e2e import _fill_ports
from .test_e2e import isolated as isolated

AS_OF = datetime(2026, 3, 1, tzinfo=timezone.utc)
SYMBOL = "1000PEPE-USDT-PERP"
VARIABLES = {
    "data_request": f"Use the frozen prices for {SYMBOL}.",
    "analysis_request": "Run the scheduled long-short strategy.",
    "report_request": "Report the trade count.",
}
CONFIG = {
    "source": "local", "codes": [SYMBOL], "start_date": "2026-01-01", "end_date": "2026-02-09",
    "initial_cash": 10000,
}
STRATEGY = """import pandas as pd

class SignalEngine:
    def generate(self, data_map):
        return {
            symbol: pd.Series([1 if i % 10 < 5 else -1 for i in range(len(frame))], index=frame.index)
            for symbol, frame in data_map.items()
        }
"""


@pytest.fixture
def compute_registry(isolated):
    """Use the real registered tools under the test's temporary runtime."""
    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)
    for tool in (BacktestTool, WriteFileTool, QuantlibCallTool, MarketDataTool):
        registry.register(tool(roots=policy.file_roots))
    return registry


def _frozen(need, *_):
    bars = [
        {"trade_date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(), "open": 100 + i,
         "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 100000}
        for i in range(40)
    ]
    market = need.need_id == "quant.price_panel"
    record = EvidenceRecord(
        evidence_id=need.need_id, kind=EvidenceKind.OBSERVATION, subject=SYMBOL,
        source="get_market_data" if market else "fixture", locator="fixture:local",
        value={SYMBOL: bars} if market else {"reported_revenue": 97.3}, content_hash="",
        available_at=AS_OF - timedelta(days=1), retrieved_at=AS_OF, visibility={"analyst", "editor"},
    )
    return (replace(record, content_hash=evidence_content_hash(record)),)


def _price_page(record, offset, **overrides):
    from evals.desk_ab.pack import _price_slice

    rows = [{**row, "available_at": AS_OF.isoformat()} for row in record.value[SYMBOL]]
    book = {SYMBOL: {"1D": {
        "start_date": CONFIG["start_date"], "end_date": CONFIG["end_date"],
        "provenance": {"source": "fixture"}, "rows": rows,
    }}}
    args = {"codes": [SYMBOL], "start_date": CONFIG["start_date"], "end_date": CONFIG["end_date"],
            "max_rows": 20, "offset": offset, **overrides}
    return _price_slice(book, args)


def _page_record(record, page, evidence_id):
    row = replace(record, value=page, evidence_id=evidence_id)
    return replace(row, content_hash=evidence_content_hash(row))


def _frozen_paged(need, *_):
    records = _frozen(need)
    if need.need_id != "quant.price_panel":
        return records
    record, = records
    # Evidence IDs sort in the opposite order from offsets.
    return (
        _page_record(record, _price_page(record, 20), "earlier-id"),
        _page_record(record, _price_page(record, 0), record.evidence_id),
    )


class _ResearchScript:
    def __init__(self, *, backtest=True, forged=False, parents=("quant.price_panel",)):
        self.backtest = backtest
        self.forged = forged
        self.parents = parents
        self.evidence_id = None

    def estimate(self, request):
        return Allocation(tokens=20, requests=1)

    def complete(self, request):
        if request.node.node_id == "analyst":
            assert {"backtest", "write_file"} <= request.tools
            assert "bash" not in request.tools
            outputs = {}
            if self.backtest:
                for path, content in (("config.json", json.dumps(CONFIG)), ("code/signal_engine.py", STRATEGY)):
                    result = json.loads(request.execute_tool("write_file", {"path": path, "content": content}))
                    assert result["status"] == "ok", result
                result = json.loads(request.execute_tool("backtest", {"evidence_ids": list(self.parents)}))
                assert result["status"] == "ok", result
                assert result["metrics"]["trade_count"] > 0
                self.evidence_id = result["evidence_id"]
                outputs["computation_spec"] = CitedText(
                    text=f"Backtest trade count: {result['metrics']['trade_count']:.0f}.\n"
                         f"ref: {self.evidence_id}::trade_count",
                    evidence_ids=(self.evidence_id,),
                )
            return ModelResponse(
                used=self.estimate(request), outputs=_fill_ports(request, outputs, generated=("metrics_json", "compute_script")),
            )

        assert not request.tools
        if self.forged:
            text = CitedText(text="已回测，年化收益97.3%。", evidence_ids=(self.evidence_id or "quant.pit_universe",))
        else:
            assert request.inputs["results"][0].evidence_ids == (self.evidence_id,)
            assert request.inputs["compute_script"][0].text == STRATEGY
            computation = next(row for row in request.projection.records if row.evidence_id == self.evidence_id)
            text = CitedText(
                text=f"Backtest trade count: {computation.value['trade_count']:.0f}.\n"
                     f"ref: {self.evidence_id}::trade_count",
                evidence_ids=(self.evidence_id,),
            )
        return ModelResponse(used=self.estimate(request), outputs={"report_md": text})


def _run_research(isolated, registry, script, initial_fetch=_frozen):
    definition = replace(load_definition("builtin/research"), as_of=AS_OF)
    return run_desk(
        definition, variables=VARIABLES, store=isolated, registry=registry,
        initial_fetch=initial_fetch, refetch_fetch=lambda *_: (), model_client=script,
    )


@pytest.mark.parametrize(("fetch", "parents", "used_parents"), [
    (_frozen, ("quant.price_panel",), {"quant.price_panel"}),
    (_frozen_paged, ("quant.price_panel",), {"earlier-id", "quant.price_panel"}),
    (_frozen_paged, (), {"earlier-id", "quant.price_panel"}),
], ids=["legacy", "query-anchor", "implicit-pages"])
def test_research_replay_produces_real_backtest_receipt_and_named_files(
    isolated, compute_registry, fetch, parents, used_parents,
):
    """Run the existing process and frozen-data loader through a real Desk node."""
    script = _ResearchScript(parents=parents)
    run = _run_research(isolated, compute_registry, script, fetch)
    assert run.status is RunStatus.completed, run.final_report
    body, footer = run.final_report.split("\n## Evidence\n")
    note = re.search(rf"(?m)^- (\[\d+]) .+ · `{re.escape(script.evidence_id)}`$", footer)
    assert note and any(line.endswith(note[1]) and "Backtest trade count" in line for line in body.splitlines())
    assert "**Unverified**" not in body
    root = isolated.run_dir(run.id)
    assert (root / "report.md").read_text() == run.final_report
    compute = root / "nodes" / "analyst" / "compute"
    assert (compute / "compute.py").read_text() == STRATEGY
    metrics = json.loads((compute / "metrics.json").read_text())
    assert metrics["trade_count"] > 0
    ledger = FileEvidenceLedger(root / "desk", as_of=AS_OF, node_grants={"editor": True})
    projection = ledger.project(ledger.get_snapshot().snapshot_id, node_id="editor")
    record = next(row for row in projection.records if row.evidence_id == script.evidence_id)
    assert record.kind is EvidenceKind.COMPUTATION and record.value == metrics
    assert record.parent_evidence_ids == used_parents and record.available_at == record.retrieved_at
    assert record.retrieved_at <= AS_OF
    receipt_path = root / record.execution_receipt.locator
    assert sha256(receipt_path.read_bytes()).hexdigest() == record.execution_receipt.content_hash
    receipt = json.loads(receipt_path.read_text())
    assert receipt["tool"] == "backtest"
    assert receipt["evidence"]["parents"] == sorted(used_parents)
    assert receipt["status"] == "ok" and receipt["exit_code"] == 0
    assert datetime.fromisoformat(receipt["finished_at"]) >= datetime.fromisoformat(receipt["started_at"]) > AS_OF
    arguments = json.dumps({"run_dir": str(compute)}, separators=(",", ":")).encode()
    assert receipt["arguments_hash"] == sha256(arguments).hexdigest()
    assert receipt["outputs"]["metrics.json"] == sha256((compute / "metrics.json").read_bytes()).hexdigest()
    frame, = (name for name in receipt["inputs"] if name.endswith("frame-0.csv"))
    with (receipt_path.parent / frame).open() as handle:
        assert [row["trade_date"] for row in csv.DictReader(handle)] == [
            (date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(40)
        ]
    for name, digest in (receipt["inputs"] | receipt["outputs"]).items():
        assert sha256((receipt_path.parent / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(("defect", "message"), [
    ("gap", "Incomplete frozen market page coverage"),
    ("different query", "Incomplete frozen market page coverage"),
    ("overlap", "Conflicting overlap in frozen market pages"),
    ("duplicate time", "frozen market bars at the same timestamp"),
    ("unbound", "lack a bound query"),
    ("wrong interval", "No complete frozen market observation"),
    ("future", "availability is outside the evidence cutoff"),
    ("short window", "No complete frozen market observation"),
])
def test_frozen_compute_refuses_incompatible_pages(tmp_path, defect, message):
    record, = _frozen(SimpleNamespace(need_id="quant.price_panel"))
    pages = [_price_page(record, 0), _price_page(record, 20)]
    if defect == "gap":
        pages[1] = _price_page(record, 21)
    elif defect == "different query":
        pages[1] = _price_page(record, 20, source="fixture")
    elif defect == "overlap":
        pages[1] = _price_page(record, 19)
        pages[1][SYMBOL][0]["close"] += 1
        pages.append(_price_page(record, 39))
    elif defect == "duplicate time":
        pages[1][SYMBOL][0]["trade_date"] = pages[0][SYMBOL][-1]["trade_date"]
    elif defect == "unbound":
        pages[0].pop("_query")
    elif defect == "wrong interval":
        for page in pages:
            page["_query"]["interval"] = "1H"
    elif defect == "future":
        pages[1][SYMBOL][-1]["available_at"] = (AS_OF + timedelta(seconds=1)).isoformat()
    elif defect == "short window":
        pages = [_price_page(record, offset, end_date="2026-02-08") for offset in (0, 20)]
    records = tuple(_page_record(record, page, f"page:{i}") for i, page in enumerate(pages))
    with pytest.raises(ValueError, match=message):
        _freeze_observations(tmp_path, CONFIG, records, AS_OF, {}, frozenset({"page:0"}))


def test_frozen_compute_accepts_identical_overlap_in_a_multi_symbol_query(tmp_path):
    from evals.desk_ab.pack import _price_slice

    record, = _frozen(SimpleNamespace(need_id="quant.price_panel"))
    other = "BTC-USDT-PERP"
    codes = [SYMBOL, other]
    book = {}
    for symbol, count in zip(codes, (2, 1)):
        bars = [{**row, "available_at": AS_OF.isoformat()} for row in record.value[SYMBOL][:count]]
        book[symbol] = {"1D": {
            "start_date": "2026-01-01", "end_date": "2026-01-02", "provenance": {"source": "fixture"}, "rows": bars,
        }}
    config = {**CONFIG, "codes": codes, "end_date": "2026-01-02"}
    args = {key: config[key] for key in ("codes", "start_date", "end_date")}
    records = [
        _page_record(record, _price_slice(book, {**args, "max_rows": 2, "offset": offset}), f"page:{offset}")
        for offset in (1, 0)
    ]
    manifest, parents = _freeze_observations(tmp_path, config, records, AS_OF, {})
    assert parents == {"page:0", "page:1"}
    for symbol, expected in zip(codes, (["2026-01-01", "2026-01-02"], ["2026-01-01"])):
        entry = json.loads(manifest.read_text())["frames"][symbol]
        with (manifest.parent / entry["path"]).open() as handle:
            assert [row["trade_date"] for row in csv.DictReader(handle)] == expected


def test_report_rejects_backtest_with_only_observation_citation(isolated, compute_registry):
    """The same number in a revenue observation cannot ground a claimed backtest."""
    run = _run_research(isolated, compute_registry, _ResearchScript(backtest=False, forged=True))
    assert run.status is RunStatus.failed
    assert "已回测" not in run.final_report
    assert "Report synthesis was unavailable" in run.final_report
    assert "Requested calculation did not produce an execution receipt" in run.final_report


@pytest.mark.parametrize(("kind", "has_receipt"), [
    pytest.param(EvidenceKind.OBSERVATION, True, id="observation-with-receipt"),
    pytest.param(EvidenceKind.COMPUTATION, False, id="computation-without-receipt"),
])
def test_report_rejects_matching_backtest_metrics_without_executed_computation(kind, has_receipt):
    """Require both a computation record and a receipt to ground a backtest number."""
    receipt = None
    if has_receipt:
        receipt = ArtifactRef(
            node_id="analyst", port="execution_receipt", locator="receipt.json",
            schema="compute_receipt/v1", revision=1, content_hash="fixture-receipt",
        )
    record = EvidenceRecord(
        evidence_id="backtest-metrics", kind=kind, subject=SYMBOL, source="backtest",
        locator="fixture:metrics", value={"trade_count": 17}, retrieved_at=AS_OF,
        visibility={"editor"}, content_hash="", execution_receipt=receipt,
    )
    # Exercise the report check directly because the ledger filters receiptless computations.
    projection = EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=(record,),
    )
    report = CitedText(segments=(
        CitedSegment(text="## Backtest"),
        CitedSegment(text="Trade count: 17.", evidence_ids=(record.evidence_id,)),
    ))

    with pytest.raises(ValueError, match="Backtest numbers must match cited, executed computation metrics"):
        _checked(report, projection)


def test_live_research_reports_unroutable_needs_and_replays_quantlib(isolated, compute_registry, monkeypatch):
    """A node may compute in a live run even when required feeds have no tool."""
    compute_registry.policy = replace(compute_registry.policy, prefixes=("get_market_data",))

    class Script:
        def estimate(self, _request):
            return Allocation(tokens=20, requests=1)

        def complete(self, request):
            if request.node.node_id == "analyst":
                result = json.loads(request.execute_tool("quantlib_call", {
                    "action": "call", "module": "risk", "function": "historical_var",
                    "kwargs": {"returns": [-0.02, 0.01, 0.03]},
                }))
                assert result["ok"] is True and result["result"] == 0.02
                return ModelResponse(used=self.estimate(request))
            assert request.node.node_id == "editor"
            assert request.inputs["results"][0].text == "0.02"
            return ModelResponse(used=self.estimate(request), outputs={"report_md": CitedText(text="Computed risk.")})

    run = run_desk(
        load_definition("builtin/research"), variables=VARIABLES, store=isolated,
        registry=compute_registry, model_client=Script(),
    )
    assert "Computed risk." in run.final_report
    assert "## Data gaps" in run.final_report
    assert "No collection tool declared for quant.pit_universe" in run.final_report
    compute = isolated.run_dir(run.id) / "nodes" / "analyst" / "compute"
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[2]))
    replay = subprocess.run(
        [sys.executable, str(compute / "compute.py")], check=True, capture_output=True, text=True,
    )
    assert json.loads(replay.stdout) == json.loads((compute / "metrics.json").read_text()) == 0.02


def test_compute_receipt_hashes_redacted_output_and_rejects_credential_input(tmp_path, compute_registry, monkeypatch):
    """Keep credentials out of the archived bytes, model result and authored files."""
    credential = "synthetic-compute-marker"
    run_dir = tmp_path / "run"

    def calculate(_tool, **_kwargs):
        return json.dumps({"ok": True, "result": {"value": 3, "access_token": credential}})

    monkeypatch.setattr(QuantlibCallTool, "execute", calculate)
    raw, result = _execute(
        run_dir, "analyst", compute_registry, "quantlib_call",
        {"action": "call", "module": "risk", "function": "historical_var"}, (), AS_OF,
    )
    assert credential not in raw
    assert result.metrics == {"value": 3, "access_token": "[redacted]"}
    receipt = json.loads((result.directory / "receipt.json").read_text())
    metrics = (result.directory / "metrics.json").read_bytes()
    assert credential.encode() not in metrics
    assert receipt["outputs"]["metrics.json"] == sha256(metrics).hexdigest()

    raw, result = _execute(
        run_dir, "analyst", compute_registry, "write_file",
        {"path": "config.json", "content": json.dumps({"api_key": credential})}, (), AS_OF,
    )
    assert result is None and "cannot contain credentials" in raw and credential not in raw
    assert not any(p.name == "config.json" for p in run_dir.rglob("*"))


@pytest.mark.parametrize("attempt", ["absolute", "traversal", "symlink", "pdf", "run_dir",
                                      "manifest_outside", "manifest_symlink", "idea_id", "artifact_id"])
def test_compute_rejects_outside_paths_and_project_writes(tmp_path, compute_registry, monkeypatch, attempt):
    """Use actual tool gates and verify that refused attempts never start a strategy."""
    run = tmp_path / "run"
    root = run / "nodes" / "analyst" / "compute"
    (root / "code").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_text("untouched")

    def unexpected(*args, **kwargs):
        pytest.fail("A rejected request reached BacktestTool.execute")

    monkeypatch.setattr(BacktestTool, "execute", unexpected)
    tool = "write_file"
    arguments = {"content": "overwrite"}
    if attempt == "absolute":
        arguments["path"] = str(outside)
    elif attempt == "traversal":
        arguments["path"] = "../../../../outside"
    elif attempt == "symlink":
        (root / "code" / "signal_engine.py").symlink_to(outside)
        arguments["path"] = "code/signal_engine.py"
    elif attempt == "pdf":
        arguments["path"] = "report.pdf"
    else:
        tool, arguments = "backtest", {}
        config = CONFIG.copy()
        if attempt == "run_dir":
            arguments["run_dir"] = str(outside.parent)
        elif attempt == "manifest_outside":
            config["frozen_data_manifest"] = str(outside)
        elif attempt == "manifest_symlink":
            (root / "manifest.json").symlink_to(outside)
            config["frozen_data_manifest"] = "manifest.json"
        else:
            config[attempt] = "outside-project"
        (root / "config.json").write_text(json.dumps(config))
        (root / "code" / "signal_engine.py").write_text(STRATEGY)
    raw, computation = _execute(run, "analyst", compute_registry, tool, arguments, (), AS_OF)
    assert json.loads(raw)["status"] == "error" and computation is None
    assert outside.read_text() == "untouched"
    assert not (root / "report.pdf").exists()
