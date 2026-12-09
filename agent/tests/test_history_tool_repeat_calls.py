"""Every ``history_data`` call reaches the current catalog (#2497).

The tool mixes reads (status, rows, storage) with state changes (start, pin,
unpin, cancel, delete). Classified as a plain read, an identical repeat was
refused as "already completed successfully", so a job polled while running
never read as complete and a pin after an unpin never ran.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool, ToolRegistry
from src.config.env_schema import EnvConfig
from src.kernel.contracts import ToolCallRequest
from src.product.context import ContextBuilder
from src.product.tool_policy import ToolPolicy
from src.tools.history_data_tool import HistoryDataTool
from tests.recording_helpers import recorder_at, run_recorded_tools


class _Quote(BaseTool):
    """A read-only tool whose result the history catalog cannot change."""

    name = "quote_probe"
    description = "Read one quote."
    parameters = {"type": "object", "properties": {"symbol": {"type": "string"}}}

    def __init__(self, calls=None):
        self.calls = calls if calls is not None else []

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return json.dumps({"status": "ok", "price": 1.0})


class _Failing(BaseTool):
    """A read-only tool that keeps failing, like a rate-limited quote."""

    name = "failing_probe"
    description = "Always fails."
    parameters = {"type": "object", "properties": {"symbol": {"type": "string"}}}

    def __init__(self, calls=None):
        self.calls = calls if calls is not None else []

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return json.dumps({"status": "error", "error": "rate limited"})


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    state = {"status": "running", "pinned": False, "calls": 0}

    def execute(self, **kwargs):
        state["calls"] += 1
        action = kwargs["action"]
        if action in {"pin", "unpin"}:
            state["pinned"] = action == "pin"
        if action == "rows" and state["status"] != "complete":
            return json.dumps({"status": "error", "error": "dataset is not finished"})
        return json.dumps({"status": "ok", "job": kwargs.get("job"), "state": state["status"],
                           "pinned": state["pinned"]})

    monkeypatch.setattr(HistoryDataTool, "execute", execute)
    registry = ToolRegistry(policy=ToolPolicy.from_config(EnvConfig()))
    registry.register(HistoryDataTool())
    registry.register(_Quote())
    failing = _Failing()
    registry.register(failing)
    agent = AgentRuntime(registry=registry, llm=SimpleNamespace(), max_iterations=8)
    agent.memory.run_dir = str(tmp_path)
    messages = []
    trace = recorder_at(tmp_path)
    counter = iter(range(100))

    def call(name="history_data", **arguments):
        tc = ToolCallRequest(id=f"h{next(counter)}", name=name, arguments=arguments)
        run_recorded_tools(agent, [tc], ContextBuilder, messages, trace, 1)
        return json.loads(messages[-1]["content"])

    yield SimpleNamespace(call=call, state=state, failing=failing)
    trace.close()


def test_a_repeated_status_reads_the_current_state(history):
    assert history.call(action="status", job="j1")["state"] == "running"
    history.state["status"] = "complete"
    assert history.call(action="status", job="j1")["state"] == "complete"


def test_pin_after_unpin_pins_again(history):
    assert history.call(action="pin", job="j1")["pinned"] is True
    assert history.call(action="unpin", job="j1")["pinned"] is False
    assert history.call(action="pin", job="j1")["pinned"] is True
    assert history.state == {"status": "running", "pinned": True, "calls": 3}


def test_a_history_call_leaves_other_reads_settled(history):
    """The catalog is read by no other tool, so its writes keep their dedup and replay state."""
    assert history.call(name="quote_probe", symbol="AAPL.US")["price"] == 1.0
    history.call(action="pin", job="j1")
    assert history.call(name="quote_probe", symbol="AAPL.US")["skipped"] is True


def test_a_history_success_does_not_unblock_another_tools_failure(history):
    for _ in range(3):
        history.call(name="failing_probe", symbol="AAPL.US")
    assert len(history.failing.calls) == 2  # blocked from the second failure on
    history.call(action="pin", job="j1")
    history.call(name="failing_probe", symbol="AAPL.US")
    assert len(history.failing.calls) == 2


def test_rows_refused_before_completion_runs_again_after_a_status_poll(history):
    for _ in range(3):
        assert history.call(action="rows", job="j1")["status"] == "error"
    calls = history.state["calls"]
    assert calls == 2
    history.state["status"] = "complete"
    assert history.call(action="status", job="j1")["state"] == "complete"
    assert history.call(action="rows", job="j1")["status"] == "ok"


def test_the_tool_is_declared_as_a_repeatable_writer():
    assert HistoryDataTool.is_readonly is False
    assert HistoryDataTool.repeatable is True
    assert HistoryDataTool.invalidates_readonly_cache is False
