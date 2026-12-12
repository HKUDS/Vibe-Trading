"""Exercise Desk's bound tool, engine parity and the real subprocess policy."""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
import yaml

from backtest.declarative_process import _isolated_command, run_isolated
from backtest.metric_keys import METRIC_KEY_CONDITIONS
from backtest.runner import _run_with_signal
from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.desk.compute import _freeze_observations
from src.desk.evidence_capture import EvidenceCapture
from src.desk.lead_compute import ComputeTool, DeclarativeBacktestSchema
from src.desk.ledger import FileEvidenceLedger
from src.desk.markdown import verify_markdown
from src.product.tool_policy import ToolPolicy
from src.tools._arguments import normalize_tool_run_dir
from src.tools.path_utils import FileRoots

_AS_OF = datetime(2025, 3, 1, tzinfo=timezone.utc)
_CODE = "AAPL.US"
_REQUEST = {
    "codes": [_CODE], "start_date": "2025-01-06", "end_date": "2025-02-28",
    "strategy": {"kind": "sma_cross", "fast_window": 2, "slow_window": 3},
}
_LIMITS = {"timeout_seconds": 20, "memory_limit_mb": 1024}


@pytest.fixture
def bound_tool(tmp_path, isolated):
    grants = {"lead": True, "analyst": True}
    capture = EvidenceCapture(FileEvidenceLedger(tmp_path / "desk", as_of=_AS_OF, node_grants=grants), grants)
    prices = [100, 101, 105, 108, 107, 101, 96, 103, 107, 110] * 4
    rows = [
        {"trade_date": day.date().isoformat(), "open": price, "close": price,
         "low": price - 1, "high": price + 1, "volume": 100000}
        for day, price in zip(pd.bdate_range("2025-01-06", periods=len(prices)), prices, strict=True)
    ]
    evidence_id = capture.capture(
        "analyst", "get_market_data", {"codes": [_CODE], "interval": "1D"},
        json.dumps({_CODE: rows}), observation=True, available_at=_AS_OF,
    )
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    tool = ComputeTool(
        DeclarativeBacktestSchema(), tmp_path / "nodes" / "analyst", owner="analyst",
        capture=capture, registry=registry, stopped=lambda: False, tools_blocked=lambda: False,
        backtest_limits=_LIMITS,
    )
    return tool, capture, evidence_id


def test_declarative_tool_uses_existing_engine_and_publishes_verified_receipt(bound_tool, tmp_path):
    tool, capture, evidence_id = bound_tool
    schema = tool.to_openai_schema()["function"]
    assert schema["name"] == "backtest_declarative"
    assert "evidence_ids" in schema["parameters"]["required"]
    assert "run_dir" not in schema["parameters"]["properties"]
    args = normalize_tool_run_dir(
        {**_REQUEST, "evidence_ids": [evidence_id]}, str(tmp_path / "nodes" / "analyst"),
    )
    result = json.loads(tool.execute(**args))
    logs = list(tmp_path.glob("nodes/analyst/compute/backtests/*/worker.log"))
    assert result["status"] == "ok", (result, [log.read_text() for log in logs])
    assert result["isolation"]["network"] in {"seatbelt", "landlock_tcp_and_python_socket_guard"}
    assert result["metrics"]["trade_count"] > 0
    snapshot_id = capture.ledger.get_snapshot().snapshot_id
    records = {row.evidence_id: row for row in capture.ledger.project(snapshot_id, node_id="lead").records}
    receipt_record = records[result["_desk_evidence"]]
    assert receipt_record.parent_evidence_ids == {evidence_id}
    receipt = json.loads((tmp_path / receipt_record.locator).read_bytes())
    assert receipt["entry_point"] == "backtest_declarative"
    assert receipt["metric_keys"] == result["metric_keys"]
    assert set(receipt["metric_keys"]) <= METRIC_KEY_CONDITIONS.keys()
    assert "risk_xray_max_drawdown" in receipt["metric_keys"]
    assert receipt["isolation"] == result["isolation"]

    class ReferenceSignal:
        def generate(self, data_map):
            return {
                code: (frame.close.rolling(2).mean() > frame.close.rolling(3).mean()).astype(float)
                for code, frame in data_map.items()
            }

    frozen, = (tmp_path / "nodes/analyst/compute/frozen").iterdir()
    reference = tmp_path / "regular-engine"
    reference.mkdir()
    roots = FileRoots("", "", str(frozen), tmp_path, tmp_path, tmp_path, tmp_path)
    config = {**_REQUEST, "source": "auto", "frozen_data_manifest": str(frozen / "manifest.json")}
    del config["strategy"]
    existing = _run_with_signal(config, reference, roots, ReferenceSignal)
    expected = json.loads((reference / "run_card.json").read_bytes())
    assert set(existing) == set(receipt["metric_keys"])
    assert result["metrics"] == expected["metrics"]
    checked = verify_markdown(
        f"| Measure | Value |\n|---|---|\n| Trade Count | {existing['trade_count']} [{receipt_record.evidence_id}] |",
        records,
    )
    assert checked.paragraphs[0].figures[0].reference == f"{receipt_record.evidence_id}:trade_count"


@pytest.mark.parametrize("changes", [
    {"strategy": "import os"},
    {"strategy": {"kind": "__import__('os')"}},
    {"strategy": {"kind": "buy_and_hold", "code": "print(1)"}},
    {"frozen_data_manifest": "/tmp/unauthorized"},
    {"run_dir": "/tmp/unauthorized"},
    {"codes": ["../../X"]},
])
def test_declarative_tool_rejects_code_and_external_paths(bound_tool, tmp_path, changes):
    tool, _, evidence_id = bound_tool
    result = json.loads(tool.execute(**{**_REQUEST, **changes}, evidence_ids=[evidence_id]))
    assert result["status"] == "error"
    assert not list(tmp_path.glob("nodes/analyst/compute/backtests/*"))


def test_declarative_tool_requires_authorized_market_evidence(bound_tool):
    tool, _, evidence_id = bound_tool
    assert "visible market evidence" in json.loads(tool.execute(**_REQUEST))["error"]
    assert "visible evidence" in json.loads(tool.execute(**_REQUEST, evidence_ids=["E999"]))["error"]
    refused = json.loads(tool.execute(**{**_REQUEST, "interval": "1H"}, evidence_ids=[evidence_id]))
    assert "No complete frozen market observation" in refused["error"]


def test_actual_worker_profile_blocks_network_and_writes_outside_run(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    source = inputs / "source"
    source.write_text("frozen")
    script = """
import pathlib, socket, sys
input_file, outside_file, own_file = map(pathlib.Path, sys.argv[1:])
assert input_file.read_text() == 'frozen'
own_file.write_text('allowed')
for target in (input_file, outside_file):
    try:
        target.write_text('denied')
    except PermissionError:
        pass
    else:
        raise AssertionError(f'write was allowed: {target}')
if sys.platform == 'linux':
    from backtest.declarative_process import _deny_worker_io
    _deny_worker_io()
try:
    with socket.socket() as s:
        s.connect(('127.0.0.1', 9))
except PermissionError:
    pass
else:
    raise AssertionError('network was allowed')
"""
    agent = str(Path(__file__).resolve().parents[2])
    command, _ = _isolated_command([
        sys.executable, "-I", "-B", "-c", f"import sys; sys.path.insert(0, {agent!r})\n{script}",
        str(source), str(tmp_path / "outside"), str(run / "own"),
    ], run.resolve())
    proc = subprocess.run(command, cwd=run, capture_output=True, text=True, timeout=10, env={"HOME": str(run)})
    assert proc.returncode == 0, proc.stderr
    assert source.read_text() == "frozen"
    assert not (tmp_path / "outside").exists()
    assert (run / "own").read_text() == "allowed"


@pytest.mark.parametrize(("limits", "expected"), [
    ({"timeout_seconds": 0.001, "memory_limit_mb": 1024}, "time limit"),
    ({"timeout_seconds": 10, "memory_limit_mb": 1}, "memory"),
])
def test_worker_resource_limits(tmp_path, bound_tool, limits, expected):
    _, capture, evidence_id = bound_tool
    snapshot = capture.ledger.get_snapshot()
    records = capture.ledger.project(snapshot.snapshot_id, node_id="analyst").records
    manifest, _ = _freeze_observations(
        tmp_path, _REQUEST, records, _AS_OF, capture.market_inputs(records), frozenset({evidence_id}),
    )
    inputs, outputs = manifest.parent, tmp_path / "outputs"
    outputs.mkdir()
    (inputs / "request.json").write_text(json.dumps(_REQUEST))
    result = run_isolated(inputs, outputs, **limits)
    assert result["status"] == "error"
    if sys.platform == "darwin" or expected == "time limit":
        assert expected in result["error"]
    assert not (outputs / "run_card.json").exists()


def test_lead_config_enables_the_tool_with_limits():
    lead_config = Path(__file__).resolve().parents[2] / "src/desk/lead.yaml"
    tools = yaml.safe_load(lead_config.read_text())["declarative_backtest"]
    assert tools["enabled"]
    assert tools["timeout_seconds"] > 0
    assert tools["memory_limit_mb"] > 0
