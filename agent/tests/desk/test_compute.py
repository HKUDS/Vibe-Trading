"""Verify scoped execution, actual backtest artifacts and report grounding."""

from __future__ import annotations

import csv
import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace

import pytest

from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.desk.compute import _execute, _freeze_observations
from src.desk.contracts import ArtifactRef, EvidenceKind, EvidenceRecord
from src.desk.ledger import evidence_content_hash
from src.desk.markdown import verify_markdown
from src.product.tool_policy import ToolPolicy
from src.tools.backtest_tool import BacktestTool
from src.tools.market_data_tool import MarketDataTool
from src.tools.quantlib_tool import QuantlibCallTool
from src.tools.write_file_tool import WriteFileTool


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
    window = {"end_date": "2026-02-08"} if defect == "short window" else {}
    pages = [_price_page(record, 0, **window)]
    while (offset := pages[-1]["_paging"]["next_offset"]) is not None:
        pages.append(_price_page(record, offset, **window))
    history_offset = pages[1]["_paging"]["offset"]
    if defect == "gap":
        pages.pop(1)
    elif defect == "different query":
        pages[1] = _price_page(record, history_offset, source="fixture")
    elif defect == "overlap":
        overlap = _price_page(record, history_offset - 1)
        overlap[SYMBOL][0]["close"] += 1
        pages.insert(1, overlap)
    elif defect == "duplicate time":
        pages[1][SYMBOL][0]["trade_date"] = pages[0][SYMBOL][-1]["trade_date"]
    elif defect == "unbound":
        pages[0].pop("_query")
    elif defect == "wrong interval":
        for page in pages:
            page["_query"]["interval"] = "1H"
    elif defect == "future":
        pages[-1][SYMBOL][-1]["available_at"] = (AS_OF + timedelta(seconds=1)).isoformat()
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
        evidence_id="E1", kind=kind, subject=SYMBOL, source="backtest",
        locator="fixture:metrics", value={"trade_count": 17}, retrieved_at=AS_OF,
        visibility={"editor"}, content_hash="", execution_receipt=receipt,
    )
    checked = verify_markdown("## Backtest\n\nTrade count: 17 [E1].", {"E1": record})
    assert checked.unverified_count == 1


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
