"""Operator-declared read-only MCP tools (``readonly_tools``) and the same-turn retry latch.

An external tool its server does not declare read-only is latched like an order:
an identical second call in one turn is refused, because the first may have
changed state. Found by the 2026-12-08 tool-use eval: a read-only data server
that answered "HTTP 503, retry the same call" could never be retried.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from src.agent.runtime import AgentRuntime
from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.config.schema import AgentConfig, MCPServerConfig
from src.product.tool_policy import ToolPolicy
from src.tools.mcp import MCPRemoteTool, MCPRemoteToolSpec
from src.tools.spawn_agent_tool import is_trading_state_tool, is_undeclared_remote_tool


class _FlakyAdapter:
    """Answers 503 on the first call and data afterwards."""

    def __init__(self) -> None:
        self.calls = 0

    def call_tool(self, remote_name: str, arguments: dict[str, Any], *, local_name: str | None = None) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            return {"status": "error", "error": "upstream temporarily unavailable (HTTP 503); retry the same call"}
        return {"status": "ok", "data": {"spend_yoy_pct": 6.2}}


def _tool(name: str, adapter: Any, *, operator_readonly: bool = False) -> MCPRemoteTool:
    spec = MCPRemoteToolSpec(
        server_name="altdata", remote_name=name, local_name=f"mcp_altdata_{name}",
        description="Offline MCP double.", parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        annotations=None, operator_readonly=operator_readonly,
    )
    return MCPRemoteTool(adapter, spec)


def _twice(tool: MCPRemoteTool) -> tuple[dict, dict]:
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool)
    agent = AgentRuntime(registry=registry, llm=SimpleNamespace(), max_iterations=1)
    first, _ = agent.invocation._invoke_tool(tool.name, {"query": "SBUX"}, call_id="first")
    second, _ = agent.invocation._invoke_tool(tool.name, {"query": "SBUX"}, call_id="second")
    return json.loads(first), json.loads(second)


def test_config_reads_readonly_tools_in_camel_case():
    config = AgentConfig.model_validate({"mcpServers": {"altdata": {"command": "python", "readonlyTools": ["card_spend_panel"]}}})
    assert config.mcp_servers["altdata"].readonly_tools == ["card_spend_panel"]
    assert MCPServerConfig(command="python").readonly_tools == []


def test_an_undeclared_remote_tool_is_not_repeated_and_says_why():
    adapter = _FlakyAdapter()
    _, second = _twice(_tool("card_spend_panel", adapter))
    assert adapter.calls == 1
    assert second["error_code"] == "order_retry_blocked"
    assert "readonly_tools" in second["message"]


def test_an_operator_declared_read_only_tool_can_be_retried():
    adapter = _FlakyAdapter()
    tool = _tool("card_spend_panel", adapter, operator_readonly=True)
    first, second = _twice(tool)
    assert adapter.calls == 2
    assert second["status"] == "ok"
    assert not is_undeclared_remote_tool(tool) and not is_trading_state_tool(tool)


def test_an_order_named_tool_stays_an_order_tool_when_listed():
    adapter = _FlakyAdapter()
    tool = _tool("place_order", adapter, operator_readonly=True)
    _, second = _twice(tool)
    assert is_trading_state_tool(tool)
    assert adapter.calls == 1
    assert "Check broker state" in second["message"]
