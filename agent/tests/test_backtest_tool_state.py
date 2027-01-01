"""The backtest tool must record state.json so evidence ingestion can tell run status.

refresh_strategy_evidence fail-closes on runs without state.json, which used to
be written only by the runtime loop — so every tool-driven run was rejected as
unknown-provenance despite complete artifacts (#1412). These tests pin the
tool-side lifecycle recording: success and failure after an engine execution,
and no state file when validation rejects the run before the engine starts.
"""

from __future__ import annotations

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import hashlib
import json
import subprocess
import sys
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import pytest

from backtest import progress
from src.kernel.progress import _set_emitter
from src.tools.backtest_tool import Runner, run_backtest


@dataclass
class _FakeRunResult:
    success: bool
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    artifacts: dict = field(default_factory=dict)


@pytest.fixture()
def tool_run_dir(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    run_dir = tmp_path / "run"
    (run_dir / "code").mkdir(parents=True)
    (run_dir / "config.json").write_text(json.dumps({"source": "yfinance"}), encoding="utf-8")
    (run_dir / "code" / "signal_engine.py").write_text("", encoding="utf-8")
    return run_dir


def _run_with_result(run_dir: Path, result: _FakeRunResult) -> dict:
    with patch("src.tools.backtest_tool.emit_progress"), patch("src.tools.backtest_tool.Runner") as runner_cls:
        runner_cls.return_value.execute.return_value = result
        return json.loads(run_backtest(str(run_dir), roots=FileRoots.from_config(get_env_config().api)))


def test_successful_run_records_state_success(tool_run_dir):
    envelope = _run_with_result(tool_run_dir, _FakeRunResult(
        success=True, exit_code=0, stdout="ordinary result\n", stderr="ordinary diagnostic\n",
    ))

    assert envelope["status"] == "ok"
    assert envelope["stdout"] == "ordinary result\n"
    assert envelope["stderr"] == "ordinary diagnostic\n"
    state = json.loads((tool_run_dir / "state.json").read_text(encoding="utf-8"))
    assert state == {"status": "success"}


def test_failed_run_records_state_failed_with_exit_code(tool_run_dir):
    envelope = _run_with_result(tool_run_dir, _FakeRunResult(success=False, exit_code=3, stderr="boom"))

    assert envelope["status"] == "error"
    state = json.loads((tool_run_dir / "state.json").read_text(encoding="utf-8"))
    assert state == {"status": "failed", "reason": "backtest engine exited with code 3"}


def test_validation_error_records_no_state(tool_run_dir):
    (tool_run_dir / "config.json").unlink()

    envelope = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))

    assert envelope["status"] == "error"
    assert not (tool_run_dir / "state.json").exists()


def test_validation_error_names_the_directory_it_checked(tool_run_dir):
    """The path matters: a caller whose run_dir was supplied by someone else
    (e.g. a swarm worker injecting the agent workspace) has no way to tell that
    the tool looked somewhere other than the path it passed."""
    (tool_run_dir / "config.json").unlink()

    envelope = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))

    assert str(tool_run_dir) in envelope["error"]
    assert "hint" in envelope, "a missing artifact names what to do next"


def test_missing_signal_engine_names_the_directory_it_checked(tool_run_dir):
    (tool_run_dir / "code" / "signal_engine.py").unlink()

    envelope = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))

    assert envelope["status"] == "error"
    assert str(tool_run_dir) in envelope["error"]
    assert "hint" in envelope


def test_timeout_records_state_failed_and_returns_error_envelope(tool_run_dir):
    with patch("src.tools.backtest_tool.emit_progress"), patch("src.tools.backtest_tool.Runner") as runner_cls:
        runner_cls.return_value.timeout = 300
        runner_cls.return_value.execute.side_effect = subprocess.TimeoutExpired(cmd="runner.py", timeout=300)
        envelope = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))

    assert envelope["status"] == "error"
    assert envelope["error"] == "backtest engine timed out after 300s"
    state = json.loads((tool_run_dir / "state.json").read_text(encoding="utf-8"))
    assert state == {"status": "failed", "reason": "backtest engine timed out after 300s"}


def test_backtest_uses_configured_tool_timeout(tool_run_dir, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_TOOL_TIMEOUT_SECONDS", "42")
    with patch("src.tools.backtest_tool.emit_progress"), patch("src.tools.backtest_tool.Runner") as runner_cls:
        runner_cls.return_value.execute.return_value = _FakeRunResult(success=True, exit_code=0)
        run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api))

    assert runner_cls.call_args.kwargs == {"timeout": 42.0}


def test_timeout_persists_partial_runner_output(tool_run_dir, monkeypatch):
    timeout = subprocess.TimeoutExpired(
        cmd="runner.py", timeout=300, output="partial stdout", stderr="partial stderr"
    )
    (tool_run_dir / "config.json").write_text(json.dumps({"source": "local", "codes": ["AAA"]}))
    events = []

    def timeout_after_fetch(self, entry_script, run_dir, *, cwd, cli_args):
        with progress.reporting(run_dir, cli_args[1], ["AAA"]):
            progress.fetched(["AAA"])
        raise timeout

    monkeypatch.setattr(Runner, "execute", timeout_after_fetch)
    _set_emitter(events.append)
    try:
        envelope = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))
    finally:
        _set_emitter(None)
    assert [event.stage for event in events] == ["validate", "fetch"]
    assert not list(tool_run_dir.glob(".progress-*.jsonl"))

    assert envelope["stdout"] == "partial stdout"
    assert envelope["stderr"] == "partial stderr"
    assert (tool_run_dir / "logs" / "runner_stdout.txt").read_text() == "partial stdout"
    assert (tool_run_dir / "logs" / "runner_stderr.txt").read_text() == "partial stderr"


def test_relay_reads_live_child_in_order_and_ignores_corruption(tool_run_dir, monkeypatch):
    codes = ["AAA", "BBB", "CCC"]
    (tool_run_dir / "config.json").write_text(json.dumps({"source": "auto", "codes": codes}))
    rows = [
        {"stage": "fetch", "symbol": "AAA", "current": 1, "total": 3},
        {"stage": "fetch", "symbol": "BBB", "current": 2, "total": 3},
        {"stage": "fallback", "symbol": "CCC", "previous": "yahoo", "replacement": "sina"},
        {"stage": "fetch", "symbol": "CCC", "current": 3, "total": 3},
        {"stage": "simulate", "engine_market": "us_equity"},
    ]
    live = threading.Event()
    events = []

    owner = ContextVar("owner")
    owner.set("test-invocation")

    def collect(event):
        assert owner.get() == "test-invocation"
        events.append((event.stage, event.current, event.total, event.message, event.detail))
        if event.stage == "fallback":
            live.set()

    def execute(self, entry_script, run_dir, *, cwd, cli_args):
        channel = progress.channel_path(run_dir, cli_args[1])
        first = b"invalid\xff\n[]\n" + b"".join(json.dumps(row).encode() + b"\n" for row in rows[:3])
        script = dedent("""
            import sys
            with open(sys.argv[1], "wb", buffering=0) as stream:
                stream.write(bytes.fromhex(sys.argv[2]))
                sys.stdin.readline()
                stream.write(bytes.fromhex(sys.argv[3]))
            print("engine output")
        """)
        # Split a valid record across writes and leave the last line for the final drain.
        tail = json.dumps(rows[3]).split(":", 1)[1] + "\n" + json.dumps(rows[4]) + "\n"
        command = [sys.executable, "-c", script, str(channel), (first + b'{"stage":').hex(), tail.encode().hex()]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                assert live.wait(5), "fallback must reach the tool before the child exits"
            finally:
                stdout, _ = child.communicate("\n", timeout=5)
        return _FakeRunResult(True, child.returncode, stdout)

    monkeypatch.setattr(Runner, "execute", execute)
    _set_emitter(collect)
    try:
        envelope = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))
    finally:
        _set_emitter(None)
    assert envelope["status"] == "ok"
    assert envelope["stdout"] == "engine output\n"
    assert [event[0] for event in events] == ["validate", "fetch", "fetch", "fallback", "fetch", "simulate", "finalize"]
    assert events[1:-1] == [
        ("fetch", 1, 3, "AAA", {"symbol": "AAA"}), ("fetch", 2, 3, "BBB", {"symbol": "BBB"}),
        ("fallback", None, None, "CCC", {"symbol": "CCC", "previous": "yahoo", "replacement": "sina"}),
        ("fetch", 3, 3, "CCC", {"symbol": "CCC"}), ("simulate", None, None, "", {"engine_market": "us_equity"}),
    ]
    assert not list(tool_run_dir.glob(".progress-*.jsonl"))


def test_progress_budget_deduplicates_and_bounds_both_ends(tmp_path, monkeypatch):
    from src.tools.backtest_progress import relay_progress

    codes = [f"S{i}" for i in range(100)]
    monkeypatch.setattr(progress, "MAX_BYTES", 450)
    events = []
    _set_emitter(events.append)
    try:
        with relay_progress(tmp_path, codes) as (token,):
            with progress.reporting(tmp_path, token, codes) as writer:
                for _ in range(2):
                    progress.switching(codes[:1], "yahoo", "sina")
                    progress.fetched(codes[:1])
                progress.fetched(codes[1:])
                writer.write("simulate", engine_market="crypto")
            path = progress.channel_path(tmp_path, token)
            body = path.read_bytes()
            assert 0 < len(body) <= progress.MAX_BYTES
            rows = [json.loads(line) for line in body.splitlines()]
            assert [r.get("symbol") for r in rows].count("S0") == 2
            assert rows[-1] == {"stage": "simulate", "engine_market": "crypto"}
            # A corrupt/oversized producer cannot publish bytes past the independent reader cap.
            with path.open("ab") as file:
                file.write(b" " * (progress.MAX_BYTES - len(body)) + b'\n{"stage":"fallback","symbol":"S9","previous":"yahoo","replacement":"sina"}\n')
    finally:
        _set_emitter(None)
    assert [e.stage for e in events] == [r["stage"] for r in rows]


def test_frozen_composite_through_real_tool_and_subprocess(tool_run_dir):
    codes = ["AAPL.US", "EURUSD.FX"]
    raw = b"timestamp,open,high,low,close,volume\n" + b"".join(
        f"2024-01-0{day},10,11,9,10,100\n".encode() for day in range(2, 6)
    )
    (tool_run_dir / "bars.csv").write_bytes(raw)
    entry = {"path": "bars.csv", "sha256": hashlib.sha256(raw).hexdigest()}
    manifest = tool_run_dir / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": 1, "interval": "1D", "frames": dict.fromkeys(codes, entry)}))
    (tool_run_dir / "config.json").write_text(json.dumps({
        "source": "local", "codes": codes, "start_date": "2024-01-02", "end_date": "2024-01-05",
        "frozen_data_manifest": str(manifest),
    }))
    (tool_run_dir / "code/signal_engine.py").write_text(
        "class SignalEngine:\n    def generate(self, data_map):\n"
        "        return {code: frame.close * 0 for code, frame in data_map.items()}\n"
    )
    events = []
    _set_emitter(events.append)
    try:
        result = json.loads(run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api)))
    finally:
        _set_emitter(None)
    assert result["status"] == "ok", result.get("stderr") or result.get("stdout")
    assert (tool_run_dir / "run_card.json").is_file()
    assert [(event.stage, event.message, event.detail) for event in events[1:-1]] == [
        ("fetch", "", None), ("fetch", codes[0], {"symbol": codes[0]}), ("fetch", codes[1], {"symbol": codes[1]}),
        ("simulate", "", {"engine_market": "composite"}),
    ]
    assert not list(tool_run_dir.glob(".progress-*.jsonl"))
def test_timeout_redacts_credential_values_before_persisting_runner_output(tool_run_dir):
    marker = "fixture_backtest_timeout_credential"
    timeout = subprocess.TimeoutExpired(
        cmd="runner.py", timeout=300,
        output=f"loading data\napi_key={marker}\n".encode(),
        stderr=f"Authorization: Bearer {marker}\nengine stalled\n".encode(),
    )
    with patch("src.tools.backtest_tool.emit_progress"), patch("src.tools.backtest_tool.Runner") as runner_cls:
        runner_cls.return_value.timeout = 300
        runner_cls.return_value.execute.side_effect = timeout
        response = run_backtest(str(tool_run_dir), roots=FileRoots.from_config(get_env_config().api))

    assert marker not in response
    stdout = (tool_run_dir / "logs" / "runner_stdout.txt").read_text(encoding="utf-8")
    stderr = (tool_run_dir / "logs" / "runner_stderr.txt").read_text(encoding="utf-8")
    assert marker not in stdout + stderr
    assert stdout == "loading data\napi_key=[redacted]\n"
    assert stderr == "Authorization: Bearer [redacted]\nengine stalled\n"
