"""A swarm node that may read market data can resolve the instrument first (#2512).

A node's request is agent-authored, so the identity ledger seeds no symbol from
it: every symbol must come through ``search_symbol``. No bundled preset lists
that resolver, so each data call was refused with ``identity_required``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import src.swarm.node as worker_mod
from src.config.accessor import get_env_config
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.tool_policy import ToolPolicy
from src.swarm.models import SwarmAgentSpec, SwarmTask
from src.swarm.node import run_node
from src.swarm.presets import list_presets, load_preset
from src.tools import build_swarm_registry
from src.tools.market_data_tool import MarketDataTool
from src.tools.symbol_search_tool import SymbolSearchTool


class _ScriptedLLM:
    """``ChatLLM`` stand-in that returns scripted responses and keeps what it was sent."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = responses
        self.sent: list[list[dict]] = []
        self.tools: list[list[dict]] = []

    def __call__(self, *args, **kwargs) -> "_ScriptedLLM":
        return self

    def close(self) -> None:
        return None

    def stream_chat(self, messages, tools=None, **_kwargs) -> LLMResponse:
        self.sent.append(list(messages))
        self.tools.append(list(tools or []))
        return self._responses[min(len(self.sent) - 1, len(self._responses) - 1)]


def _resolve(self, **kwargs) -> str:
    return json.dumps({"ok": True, "data": {
        "query": kwargs["query"], "sources": {"fixture": "ok"},
        "candidates": [{"symbol": "QQQ.US", "market": "us"}],
    }})


def test_a_market_data_node_resolves_and_receives_data(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    fetched: list[list[str]] = []

    def bars(self, **kwargs) -> str:
        fetched.append(list(kwargs["codes"]))
        return json.dumps({"QQQ.US": [{"trade_date": "2026-12-01", "close": 500.0}]})

    monkeypatch.setattr(SymbolSearchTool, "execute", _resolve)
    monkeypatch.setattr(MarketDataTool, "execute", bars)
    llm = _ScriptedLLM([
        LLMResponse(tool_calls=[ToolCallRequest(id="s1", name="search_symbol", arguments={"query": "QQQ.US"})]),
        LLMResponse(tool_calls=[ToolCallRequest(id="m1", name="get_market_data", arguments={
            "codes": ["QQQ.US"], "start_date": "2026-11-01", "end_date": "2026-12-01"})]),
        LLMResponse(content="QQQ closed at 500 on 2026-12-01, the last bar the data tool returned."),
    ])
    agent = SwarmAgentSpec(id="bull", role="Bull", system_prompt="Argue the bull case.",
                           tools=["get_market_data"], skills=[], max_iterations=4, timeout_seconds=60)
    task = SwarmTask(id="t1", agent_id="bull", prompt_template="Analyse QQQ.US.")
    with patch.object(worker_mod, "ChatLLM", llm):
        result = run_node(
            policy=ToolPolicy.from_config(get_env_config()), agent_spec=agent, task=task,
            upstream_summaries={}, user_vars={}, run_dir=tmp_path, event_callback=None,
        )

    assert fetched == [["QQQ.US"]], [m.get("content") for m in llm.sent[-1] if m.get("role") == "tool"]
    assert result.status == "completed"
    assert "search_symbol" in {tool["function"]["name"] for tool in llm.tools[0]}
    assert "search_symbol" in llm.sent[0][0]["content"]


def test_every_preset_worker_with_symbol_tools_gets_the_resolver() -> None:
    policy = ToolPolicy.from_config(get_env_config())
    missing = []
    for summary in list_presets():
        for agent in load_preset(summary["name"]).get("agents", []):
            tools = agent.get("tools") or []
            if "get_market_data" in tools and "search_symbol" not in build_swarm_registry(tools, policy=policy).tool_names:
                missing.append(f"{summary['name']}:{agent['id']}")
    assert not missing


def test_a_node_without_symbol_tools_is_not_given_the_resolver() -> None:
    registry = build_swarm_registry(["write_file"], policy=ToolPolicy.from_config(get_env_config()))
    assert "search_symbol" not in registry.tool_names
