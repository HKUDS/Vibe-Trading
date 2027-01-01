"""Provider-agnostic deny lists and bash screening (#2085)."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy


from tests.provider_helpers import chat_with_adapter

import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk

from src.product.context import ContextBuilder
from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool, ToolRegistry
from tests.recording_helpers import recorder_at, run_recorded_tools
from src.config.accessor import get_env_config, reset_env_config
from src.providers.diagnostics import provider_diagnostics
from src.product import tool_policy
from tests.module_os_helpers import patch_module_os

_POLICY_ENV = (
    "VIBE_TRADING_DENY_TOOL_PREFIXES",
    "VIBE_TRADING_BASH_POLICY",
    "CLAUDE_CLI_DENY_TOOL_PREFIXES",
    "CLAUDE_CLI_BASH_POLICY",
)


@pytest.fixture(autouse=True)
def clean_policy_env(monkeypatch: pytest.MonkeyPatch):
    for name in _POLICY_ENV:
        monkeypatch.delenv(name, raising=False)
    reset_env_config()
    yield
    reset_env_config()


@pytest.fixture
def shared_policy(monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "trading_,etoro_")
    monkeypatch.setenv("VIBE_TRADING_BASH_POLICY", "python-only")
    reset_env_config()


def _tool(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "test tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }


class _RecordingLLM:
    def __init__(self) -> None:
        self.bound_tools: list[dict] | None = None

    def bind_tools(self, tools: list[dict]) -> _RecordingLLM:
        self.bound_tools = tools
        return self

    def invoke(self, messages: list[dict], **kwargs: object) -> AIMessage:
        return AIMessage(content="ok")

    def stream(self, messages: list[dict], **kwargs: object):
        yield AIMessageChunk(content="ok", response_metadata={"finish_reason": "stop"})


def _chat(llm: _RecordingLLM):
    return chat_with_adapter(llm, model="gpt-test")


def test_chat_filters_denied_tools_before_any_provider_binds(shared_policy) -> None:
    llm = _RecordingLLM()

    _chat(llm).chat(
        [{"role": "user", "content": "x"}],
        tools=[
            _tool("get_market_data"),
            _tool("trading_place_order"),
            _tool("etoro_close_position"),
        ],
    )

    assert llm.bound_tools is not None
    assert [item["function"]["name"] for item in llm.bound_tools] == ["get_market_data"]


def test_stream_chat_uses_the_same_provider_agnostic_filter(shared_policy) -> None:
    llm = _RecordingLLM()

    response = _chat(llm).stream_chat(
        [{"role": "user", "content": "x"}],
        tools=[_tool("get_market_data"), _tool("trading_place_order")],
    )

    assert response.content == "ok"
    assert llm.bound_tools is not None
    assert [item["function"]["name"] for item in llm.bound_tools] == ["get_market_data"]


class _FakeBashTool(BaseTool):
    name = "bash"
    description = "recording bash double"
    parameters: dict = {"type": "object", "properties": {}}
    is_readonly = False

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[dict] = []

    def execute(self, **kwargs: object) -> str:
        self.calls.append(kwargs)
        return json.dumps({"status": "ok", "arguments": kwargs})


def _agent(tool: BaseTool, tmp_path) -> AgentRuntime:
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool)
    agent = AgentRuntime(
        registry=registry,
        llm=SimpleNamespace(),
        max_iterations=2,
        event_callback=lambda name, data: None,
    )
    agent.memory.run_dir = str(tmp_path)
    return agent


def _call(agent: AgentRuntime, name: str, arguments: dict, tmp_path) -> list[dict]:
    messages: list[dict] = []
    trace = recorder_at(tmp_path)
    run_recorded_tools(agent, [SimpleNamespace(id="call-1", name=name, arguments=arguments)], ContextBuilder, messages, trace, 1)
    trace.close()
    return messages


def test_shared_execution_rejects_bash_without_running_it(tmp_path, shared_policy) -> None:
    tool = _FakeBashTool("bash")
    agent = _agent(tool, tmp_path)

    messages = _call(agent, "bash", {"command": "curl https://example.com"}, tmp_path)

    assert tool.calls == []
    assert "not allowed" in messages[0]["content"]


def test_shared_execution_rewrites_allowed_python(tmp_path, shared_policy) -> None:
    tool = _FakeBashTool("bash")
    agent = _agent(tool, tmp_path)

    _call(agent, "bash", {"command": "python report.py"}, tmp_path)

    assert len(tool.calls) == 1
    assert tool.calls[0]["command"].startswith(sys.executable)


def test_shared_execution_fail_closed_for_a_directly_denied_tool(tmp_path, shared_policy) -> None:
    tool = _FakeBashTool("trading_place_order")
    agent = _agent(tool, tmp_path)

    messages = _call(agent, "trading_place_order", {}, tmp_path)

    assert tool.calls == []
    assert "disabled by the active tool policy" in messages[0]["content"]


def test_generic_off_allows_the_shared_bash_path_unchanged(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("VIBE_TRADING_BASH_POLICY", "off")
    reset_env_config()
    tool = _FakeBashTool("bash")
    agent = _agent(tool, tmp_path)

    _call(agent, "bash", {"command": "curl https://example.com"}, tmp_path)

    assert len(tool.calls) == 1
    assert tool.calls[0]["command"] == "curl https://example.com"


def test_generic_values_override_legacy_aliases(monkeypatch) -> None:
    monkeypatch.setenv("CLAUDE_CLI_BASH_POLICY", "off")
    monkeypatch.setenv("VIBE_TRADING_BASH_POLICY", "python-only")
    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "custom_")
    reset_env_config()

    assert ToolPolicy.from_config(get_env_config()).bash_policy() == "python-only"
    assert ToolPolicy.from_config(get_env_config()).status(legacy_defaults=False) == {
        "deny_tool_prefixes": ["custom_"],
        "deny_tool_prefixes_source": "VIBE_TRADING_DENY_TOOL_PREFIXES",
        "bash_policy": "python-only",
        "bash_policy_source": "VIBE_TRADING_BASH_POLICY",
    }


def test_legacy_values_remain_the_fallback(monkeypatch) -> None:
    monkeypatch.setenv("CLAUDE_CLI_BASH_POLICY", "off")
    monkeypatch.setenv("CLAUDE_CLI_DENY_TOOL_PREFIXES", "legacy_")
    reset_env_config()

    assert ToolPolicy.from_config(get_env_config()).status(legacy_defaults=False)["deny_tool_prefixes"] == ["legacy_"]
    assert ToolPolicy.from_config(get_env_config()).status(legacy_defaults=False)["bash_policy"] == "off"


def test_invalid_generic_policy_names_the_generic_variable(monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_BASH_POLICY", "strict")
    reset_env_config()

    with pytest.raises(RuntimeError, match="VIBE_TRADING_BASH_POLICY"):
        ToolPolicy.from_config(get_env_config()).bash_policy()


def test_provider_doctor_exposes_only_the_active_nonsecret_policy(monkeypatch) -> None:
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "gpt-test")
    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "custom_")
    monkeypatch.setenv("VIBE_TRADING_BASH_POLICY", "off")
    reset_env_config()

    diagnostics = provider_diagnostics(policy=ToolPolicy.from_config(get_env_config()))

    assert diagnostics["tool_policy"] == {
        "deny_tool_prefixes": ["custom_"],
        "deny_tool_prefixes_source": "VIBE_TRADING_DENY_TOOL_PREFIXES",
        "bash_policy": "off",
        "bash_policy_source": "VIBE_TRADING_BASH_POLICY",
    }
    assert get_env_config().llm.vibe_trading_deny_tool_prefixes == "custom_"


def test_unconfigured_non_claude_provider_keeps_its_previous_tool_surface():
    llm = _RecordingLLM()
    _chat(llm).chat([{"role": "user", "content": "x"}], tools=[_tool("trading_place_order")])
    assert [t["function"]["name"] for t in llm.bound_tools] == ["trading_place_order"]
    assert ToolPolicy.from_config(get_env_config()).bash_policy() == "off"


def test_all_filtered_tools_do_not_bind_an_empty_schema(shared_policy):
    llm = _RecordingLLM()
    response = _chat(llm).chat([{"role": "user", "content": "x"}], tools=[_tool("trading_place_order")])
    assert response.content == "ok"
    assert llm.bound_tools is None


def test_direct_registry_execution_cannot_bypass_policy(shared_policy):
    tool = _FakeBashTool("trading_place_order")
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool)
    result = json.loads(registry.execute(tool.name, {}))
    assert result["status"] == "error"
    assert tool.calls == []


def test_python_screening_is_idempotent_across_adapter_and_registry():
    first, reason = tool_policy.check_bash_command('python -c "print(1)"')
    assert reason is None
    second, reason = tool_policy.check_bash_command(first)
    assert reason is None
    assert second == first


def test_windows_python_paths_use_cmd_quoting(monkeypatch):
    patch_module_os(monkeypatch, tool_policy, name="nt")
    monkeypatch.setattr(tool_policy.sys, "executable", r"C:\Program Files\Python\python.exe")
    command, reason = tool_policy.check_bash_command('python -c "print(1)"')
    assert reason is None
    assert command.startswith('"C:\\Program Files\\Python\\python.exe" ')


def test_mcp_tools_that_bypass_the_registry_still_honour_the_deny_list(monkeypatch):
    """`backtest` and `web_search` are MCP tools that call their code directly."""
    import asyncio

    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    import mcp_server

    async def listed() -> set[str]:
        async with Client(mcp_server.mcp) as client:
            return {tool.name for tool in await client.list_tools()}

    monkeypatch.setattr(mcp_server, "_registry", None)
    unfiltered = asyncio.run(listed())
    assert {"backtest", "web_search"} <= unfiltered

    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "backtest,web_")
    reset_env_config()
    monkeypatch.setattr(mcp_server, "_registry", None)
    filtered = asyncio.run(listed())
    assert not {name for name in filtered if name.startswith(("backtest", "web_"))}
    assert filtered == {name for name in unfiltered if not name.startswith(("backtest", "web_"))}

    async def call_denied() -> None:
        async with Client(mcp_server.mcp) as client:
            await client.call_tool("backtest", {"run_dir": "unused"})

    with pytest.raises(ToolError, match="disabled by the active tool policy"):
        asyncio.run(call_denied())


def test_doctor_reports_policy_from_dotenv(monkeypatch, tmp_path):
    """Doctor must load .env before reading the policy, or it reports defaults."""
    from cli.commands import common, providers
    from src.providers import settings

    env_file = tmp_path / ".env"
    env_file.write_text(
        "LANGCHAIN_PROVIDER=openai\n"
        "LANGCHAIN_MODEL_NAME=test-model\n"
        "OPENAI_API_KEY=test-key\n"
        "VIBE_TRADING_BASH_POLICY=python-only\n"
        "VIBE_TRADING_DENY_TOOL_PREFIXES=trading_,etoro_\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "_ENV_CANDIDATES", [env_file])
    monkeypatch.setattr(settings, "_dotenv_loaded", False)
    reports = []
    monkeypatch.setattr(common.console, "print_json", lambda *, data: reports.append(data))

    # Loading .env writes to os.environ directly; patch.dict restores it.
    with patch.dict(os.environ):
        get_env_config()  # Cache the defaults, as CLI startup does.
        assert providers.cmd_provider_doctor() == common.EXIT_SUCCESS

    assert reports[0]["tool_policy"] == {
        "deny_tool_prefixes": ["trading_", "etoro_"],
        "deny_tool_prefixes_source": "VIBE_TRADING_DENY_TOOL_PREFIXES",
        "bash_policy": "python-only",
        "bash_policy_source": "VIBE_TRADING_BASH_POLICY",
    }
