"""Exercise the frozen registry through the actual classic node and run entries."""

from __future__ import annotations

import json
import threading

import pytest

from evals.desk_ab.live import _grounding, _replay_tools
from evals.desk_ab.snapshot import load_plan, market_evidence
from src.config.accessor import get_env_config
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.tool_policy import ToolPolicy
from src.swarm import node, runtime
from src.swarm.models import RunStatus, SwarmAgentSpec, SwarmTask
from src.swarm.store import SwarmStore
from src.tools.market_data_tool import MarketDataTool


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """Build an offline package and fail on any real research tool invocation."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    case = load_plan()[0][0]

    def rows(**args):
        symbol = args["codes"][0]
        return {
            "_provenance": {symbol: {"source": "sina", "adjustment": "raw", "quote_currency": "USD"}},
            symbol: [
                {"trade_date": case["previous"], "close": 101},
                {"trade_date": case["day"], "close": 102},
            ],
        }

    evidence = market_evidence(case, rows)
    policy = ToolPolicy.from_config(get_env_config())
    envelope = {"case": case, "evidence": evidence}
    replay = _replay_tools(envelope, policy)

    def no_fetch(*args, **kwargs):
        pytest.fail("A native market data tool reached execution")

    monkeypatch.setattr(MarketDataTool, "execute", no_fetch)
    return case, node.FrozenTools(replay, _grounding(envelope), "Identical question"), policy


def test_frozen_start_run_skips_prefetch_and_threads_bindings_to_node(tmp_path, monkeypatch, frozen):
    case, bindings, policy = frozen
    store = SwarmStore(tmp_path / "runs")
    finished = threading.Event()
    captured = []

    def run_node(**kw):
        captured.append((kw["frozen_tools"], kw["grounding_block"]))
        return node.WorkerResult(status="completed", summary="Frozen result")

    def no_prefetch(*args):
        pytest.fail("Frozen run attempted live prefetch")

    monkeypatch.setattr(runtime, "run_node", run_node)
    monkeypatch.setattr(runtime.SwarmRuntime, "_prefetch_grounding_data", no_prefetch)
    monkeypatch.setattr(runtime, "invalidate_mcp_specs_cache", no_prefetch)
    run = runtime.SwarmRuntime(store, policy=policy).start_run(
        case["preset"], case["variables"], frozen_tools=bindings,
        live_callback=lambda event: finished.set() if event.type == "run_completed" else None,
    )
    assert finished.wait(10)
    saved = store.load_run(run.id)
    assert saved.status == RunStatus.completed
    assert saved.grounding_data == bindings.grounding
    assert captured and all(got is bindings and case["day"] in block for got, block in captured)


def _call(call_id, name, **arguments):
    return ToolCallRequest(id=call_id, name=name, arguments=arguments)


def test_frozen_node_replays_exact_calls_and_rejects_removed_tools(tmp_path, monkeypatch, frozen):
    case, bindings, policy = frozen
    observed = []
    arguments = {"codes": ["AAPL.US"], "start_date": case["previous"], "end_date": case["day"]}
    responses = iter((
        LLMResponse(tool_calls=[_call("symbol", "search_symbol", query="AAPL.US")]),
        LLMResponse(tool_calls=[
            _call("valid", "get_market_data", **arguments),
            _call("outside", "get_market_data", **{**arguments, "start_date": "2025-01-01"}),
            _call("web", "read_url", url="https://invalid.invalid"),
            _call("bash", "bash", command="echo unwanted"),
            _call("factor", "factor_analysis"),
        ]),
        LLMResponse(content="Market close based on frozen evidence.", finish_reason="stop"),
    ))

    class ScriptedLLM:
        def stream_chat(self, messages, *, tools=None, **kwargs):
            observed.append((list(messages), tools))
            return next(responses)

        def close(self):
            pass

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ScriptedLLM())
    names = ["bash", "read_url", "get_market_data", "factor_analysis"]
    spec = SwarmAgentSpec(id="analysis", role="Analyst", system_prompt="Research.", tools=names)
    task = SwarmTask(id="research", agent_id=spec.id, prompt_template="Analyse {target}.")
    result = node.run_node(
        spec, task, {"earlier": "Preceding analysis"}, {"target": "AAPL.US"}, tmp_path / "node-run",
        include_shell_tools=True, frozen_tools=bindings, policy=policy,
    )
    assert result.status == "completed"
    assert {t["function"]["name"] for t in observed[0][1]} == {"search_symbol", "get_market_data"}
    first = next(item["content"] for item in observed[0][0] if item["role"] == "user")
    assert first.startswith(bindings.prompt + "\n\n")
    tool_results = {
        item["tool_call_id"]: json.loads(item["content"])
        for item in observed[-1][0] if item["role"] == "tool"
    }
    assert tool_results["valid"]["AAPL.US"][-1]["close"] == "102"
    assert "No frozen receipt" in tool_results["outside"]["error"]
    for absent in ("web", "bash", "factor"):
        assert tool_results[absent]["error"]


def test_supplied_none_preserves_default_registry_and_user_input(tmp_path, monkeypatch, frozen):
    _, _, policy = frozen
    seen = []

    class ScriptedLLM:
        def stream_chat(self, messages, *, tools=None, **kwargs):
            seen.append((messages, tools))
            return LLMResponse(content="Report from the conventional worker.", finish_reason="stop")

        def close(self):
            pass

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ScriptedLLM())
    spec = SwarmAgentSpec(id="analyst", role="Analyst", system_prompt="Research.", tools=["read_url"])
    task = SwarmTask(id="research", agent_id=spec.id, prompt_template="Analyse {target}.")
    result = node.run_node(
        spec, task, {}, {"target": "AAPL.US"}, tmp_path / "plain", frozen_tools=None, policy=policy,
    )
    assert result.status == "completed"
    assert {t["function"]["name"] for t in seen[0][1]} == {"read_url"}
    assert next(item["content"] for item in seen[0][0] if item["role"] == "user") == "Analyse AAPL.US."
