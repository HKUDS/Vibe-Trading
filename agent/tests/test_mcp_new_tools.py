"""MCP exposure of the institutional-research & alternative-data tools.

Covers the four tools that reach the MCP surface by mirroring their own JSON
Schema (``get_institutional_holdings`` / ``etf_holdings`` /
``prediction_market`` / ``research_papers``) and the red-line regression that
guards *which* tools the MCP server is allowed to surface at all.

No network: the only test that actually invokes a tool swaps the mcp_server
registry for a recording fake, so nothing reaches SEC / Polymarket / arXiv.
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import asyncio
import json
import importlib
import sys
from pathlib import Path
from typing import Any

import pytest
from src.agent.tools import BaseTool, ToolRegistry
from src.product.resources.hooks import HookDecision

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

MIRRORED_TOOL_NAMES = (
    "get_institutional_holdings",
    "etf_holdings",
    "prediction_market",
    "research_papers",
)

# Tools that mutate state (is_readonly is not True on the agent side) but are
# sanctioned sandbox/session writes: Alpha Bench reports, backtest runs, session
# files, swarm launches, research-goal bookkeeping, selecting which broker
# profile subsequent READS use, and refresh_strategy_evidence (Phase 2, plan
# D13: rebuilds ONLY the disposable facade-owned evidence cache from local run
# artifacts — never Alpha Zoo/SDM sources of truth, no network, no credentials)
# — not broker order flow.
#
# This snapshot is the regression gate: adding an MCP tool that mutates
# anything outside this list must fail the suite loudly.
KNOWN_MUTATING_MCP_TOOLS = frozenset(
    {
        "add_goal_evidence",
        "alpha_bench",
        "backtest",
        # Starts, pins, cancels and deletes local history datasets (#2497);
        # no broker or order path.
        "history_data",
        # Only simulated accounts and research artifacts. The MCP contract
        # below exercises the actual wrapper and rejects broker arguments.
        "paper_trade",
        # Writes only saved research jobs and sandbox backtest artifacts;
        # request actions cannot place or cancel broker orders.
        "research_lab",
        # Research projects (#2518): the MCP tool takes only adapt and
        # refresh_evidence, which replaced adapt_strategy and
        # refresh_strategy_evidence (the project store and its disposable
        # regime-evidence cache; no broker or order path).
        "project_write",
        # Starts or cooperatively cancels local Desk research.
        "run_desk",
        "desk_runs",
        "start_research_goal",
        "trading_select_connection",
        "update_research_goal_status",
        "update_research_goal",
        "write_file",
    }
)


def _import_mcp_server():
    """Import ``agent/mcp_server.py`` without executing ``main()``.

    Returns:
        The imported mcp_server module.
    """
    agent_dir = Path(__file__).resolve().parent.parent
    if str(agent_dir) not in sys.path:
        sys.path.insert(0, str(agent_dir))
    if "mcp_server" in sys.modules:
        return sys.modules["mcp_server"]
    return importlib.import_module("mcp_server")


def _mcp_tools() -> dict[str, Any]:
    """Return the registered MCP tools keyed by name (public async API)."""
    mod = _import_mcp_server()
    return {tool.name: tool for tool in asyncio.run(mod.mcp.list_tools())}


def _tool_classes() -> dict[str, Any]:
    """Return the mirrored tool classes keyed by their tool name."""
    mod = _import_mcp_server()
    return {cls.name: cls for cls in mod._mirrored_tool_classes()}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_institutional_research_tools_are_exposed_via_mcp() -> None:
    """All four institutional-research tools must reach the MCP surface."""
    registered = set(_mcp_tools())

    missing = set(MIRRORED_TOOL_NAMES) - registered
    assert not missing, (
        f"MCP server is missing institutional-research tools: {sorted(missing)}. "
        "Check _mirrored_tool_classes() in mcp_server.py."
    )


def test_mcp_tool_count_covers_the_mirrored_tools() -> None:
    """The MCP surface must not shrink below the documented 59 tools."""
    tools = _mcp_tools()

    assert (
        len(tools) >= 59
    ), f"Expected at least 59 MCP tools (55 pre-existing + 4 mirrored), found {len(tools)}."


def test_mirrored_tool_names_match_the_agent_side_registry() -> None:
    """MCP must expose these tools under their agent-side names, not aliases.

    A renamed wrapper would make the MCP call route to a tool the local
    registry does not have, which only shows up as a 'Tool not found' envelope
    at call time.
    """
    from src.tools import build_registry

    registry = build_registry(policy=ToolPolicy.from_config(get_env_config()))

    for name in MIRRORED_TOOL_NAMES:
        assert (
            registry.get(name) is not None
        ), f"{name} is exposed via MCP but absent from the agent registry"


# ---------------------------------------------------------------------------
# One schema, not two
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", MIRRORED_TOOL_NAMES)
def test_schema_is_the_tool_class_schema(name: str) -> None:
    """The advertised MCP schema must BE the tool's own schema, not a copy that drifts."""
    tool_cls = _tool_classes()[name]
    mcp_tool = _mcp_tools()[name]

    assert mcp_tool.parameters == tool_cls.parameters, (
        f"{name}: MCP inputSchema diverged from the tool class' parameters. "
        "The MCP wrapper must read the schema from the tool class."
    )
    # to_mcp_tool() is what a client actually receives.
    assert mcp_tool.to_mcp_tool().inputSchema == tool_cls.parameters


@pytest.mark.parametrize("name", MIRRORED_TOOL_NAMES)
def test_description_is_the_tool_class_description(name: str) -> None:
    """MCP clients get the tool's own self-contained description, verbatim."""
    tool_cls = _tool_classes()[name]
    mcp_tool = _mcp_tools()[name]

    assert mcp_tool.description == tool_cls.description
    assert mcp_tool.description, f"{name} exposes an empty description to MCP clients"


@pytest.mark.parametrize("name", MIRRORED_TOOL_NAMES)
def test_schema_is_isolated_from_the_class_attribute(name: str) -> None:
    """The registered schema must be a snapshot, so MCP cannot mutate tool state."""
    tool_cls = _tool_classes()[name]
    mcp_tool = _mcp_tools()[name]

    assert mcp_tool.parameters is not tool_cls.parameters


@pytest.mark.parametrize("name", MIRRORED_TOOL_NAMES)
def test_mirrored_tools_announce_the_same_result_envelope(name: str) -> None:
    """Mirrored tools must return the same wrapped-string envelope as the hand-written ones."""
    tools = _mcp_tools()

    assert tools[name].output_schema == tools["get_fund_flow"].output_schema


# ---------------------------------------------------------------------------
# Read-only red line
# ---------------------------------------------------------------------------


def test_order_placing_tools_are_never_exposed_via_mcp() -> None:
    """Order placement / cancellation must never appear on the MCP surface."""
    from src.tools.trading_connector_tool import (
        TradingCancelOrderTool,
        TradingPlaceOrderTool,
    )

    registered = set(_mcp_tools())
    order_tools = {TradingPlaceOrderTool.name, TradingCancelOrderTool.name}

    leaked = order_tools & registered
    assert (
        not leaked
    ), f"Order-placing tools leaked onto the MCP surface: {sorted(leaked)}"


def test_paper_mcp_writes_local_ledger_only(tmp_path, monkeypatch):
    from fastmcp import Client

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    mod = _import_mcp_server()

    async def exercise():
        async with Client(mod.mcp) as client:
            async def submit(action, **params):
                result = await client.call_tool("paper_trade", {"action": action, "params": params})
                return json.loads(result.content[0].text)

            params = dict(label="Test", base_currency="USD", cash=1000, request_id="create-1")
            assert "error" in await submit("create", **params, environment="live")
            assert "error" in await submit("place_order", broker="ibkr")
            assert not (tmp_path / "paper" / "paper.db").exists()
            account = await submit("create", **params)
            aid = account["id"]
            assert "error" in await submit("order", account_id=aid, symbol="AAPL.US", side="buy",
                                           qty=1, request_id="order-1", connection_id="live")
            result = await client.call_tool("paper_account", {"action": "show", "account_id": aid})
            state = json.loads(result.content[0].text)
            assert state["id"] == aid and not state["orders"] and not state["fills"]

    asyncio.run(exercise())
    assert (tmp_path / "paper" / "paper.db").is_file()


def test_no_unexpected_mutating_tool_is_exposed_via_mcp() -> None:
    """No tool with ``is_readonly=False`` may join the MCP surface.

    The MCP server exposes read-only or sandbox-research tools only. A handful
    of pre-existing sandbox writers are grandfathered in
    (KNOWN_MUTATING_MCP_TOOLS); anything else showing up here means a mutating
    tool was newly exposed, which is a red-line violation.
    """
    from src.tools import build_registry

    registry = build_registry(policy=ToolPolicy.from_config(get_env_config()))

    exposed_mutating = {
        name
        for name in _mcp_tools()
        if (tool := registry.get(name)) is not None and tool.is_readonly is not True
    }

    assert exposed_mutating <= KNOWN_MUTATING_MCP_TOOLS, (
        "Mutating tools newly exposed via MCP: "
        f"{sorted(exposed_mutating - KNOWN_MUTATING_MCP_TOOLS)}"
    )


def test_every_mirrored_tool_is_readonly() -> None:
    """The tools added through the mirroring path are all read-only."""
    for name, cls in _tool_classes().items():
        assert (
            cls.is_readonly is True
        ), f"{name} is not read-only and must not be mirrored"


def test_register_mirrored_tool_refuses_a_non_readonly_class(caplog) -> None:
    """The mirroring helper is a structural gate, not a convention.

    A mutating class handed to ``_register_mirrored_tool`` must be refused and
    must not end up on the MCP surface.
    """
    mod = _import_mcp_server()

    class _MutatingTool:
        name = "definitely_not_readonly_probe"
        description = "probe"
        parameters = {"type": "object", "properties": {}, "required": []}
        is_readonly = False

    with caplog.at_level("ERROR"):
        registered = mod._register_mirrored_tool(_MutatingTool)

    assert registered is False
    assert _MutatingTool.name not in _mcp_tools()
    assert any("read-only" in record.message for record in caplog.records)


# ---------------------------------------------------------------------------
# Call forwarding
# ---------------------------------------------------------------------------


class _RecordingRegistry(ToolRegistry):
    """Stand-in for the local tool registry that records the forwarded call."""

    def __init__(self) -> None:
        super().__init__(policy=ToolPolicy.from_config(get_env_config()))
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(self, name: str, params: dict[str, Any]) -> str:
        """Record the call and return a JSON envelope like the real registry."""
        self.calls.append((name, params))
        return '{"status": "ok"}'


@pytest.mark.parametrize("outcome", ["policy", "hook", "error", "success"])
def test_direct_mcp_tool_uses_policy_then_hooks(monkeypatch, outcome) -> None:
    from types import SimpleNamespace

    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    mod = _import_mcp_server()
    tool_name = "get_research_goal"
    steps = []

    def policy(name, params):
        steps.append(("policy", name))
        assert params == {"session_id": "caller-session"}
        return outcome != "policy", "policy refused the call", {"session_id": "prepared-session"}

    def hook(event, payload):
        steps.append((event, payload["tool_name"]))
        assert payload["arguments"] == {"session_id": "prepared-session"}
        if event == "PostToolUse":
            assert payload["status"] == ("error" if outcome == "error" else "ok")
            assert "sample-private-value" not in payload["result"]
        return HookDecision(
            event, "deny" if outcome == "hook" else "allow", reason="hook refused the call",
        )

    def get_snapshot(session_id):
        steps.append(("execute", tool_name))
        assert session_id == "prepared-session"
        if outcome == "error":
            raise RuntimeError("probe failed with api_key=sample-private-value")
        return {"title": "probe", "api_key": "sample-private-value"}

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    monkeypatch.setattr(registry, "check_policy", policy)
    registry.hooks = SimpleNamespace(run=hook)
    monkeypatch.setattr(mod, "_registry", registry)
    injected_store = SimpleNamespace(get_current_snapshot=get_snapshot)
    monkeypatch.setattr(mod, "_get_goal_store", lambda: injected_store)

    async def call():
        async with Client(mod.mcp) as client:
            return await client.call_tool(tool_name, {"session_id": "caller-session"})

    expected = [("policy", tool_name)]
    if outcome != "policy":
        expected.append(("PreToolUse", tool_name))
    if outcome in {"policy", "hook"}:
        with pytest.raises(ToolError, match=f"{outcome} refused the call"):
            asyncio.run(call())
    else:
        if outcome == "error":
            with pytest.raises(ToolError, match="probe failed") as excinfo:
                asyncio.run(call())
            assert "sample-private-value" not in str(excinfo.value)
        else:
            result = asyncio.run(call())
            assert "sample-private-value" not in result.content[0].text
        expected.extend([("execute", tool_name), ("PostToolUse", tool_name)])
    assert steps == expected


def test_key_gated_diagnostic_uses_the_parent_registry_policy(monkeypatch) -> None:
    mod = _import_mcp_server()

    class DiagnosticTool(BaseTool):
        name = "diagnostic_probe"

        def execute(self, **kwargs):
            pytest.fail("denied diagnostic tool executed")

    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "diagnostic_")
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    monkeypatch.setattr(mod, "_registry", registry)
    monkeypatch.setattr(mod, "_key_gated_tool_classes", lambda: {DiagnosticTool.name: DiagnosticTool})
    result = json.loads(mod._execute_key_gated(DiagnosticTool.name, {}))
    assert result == {"status": "error", "skipped": True, "error": "diagnostic_probe is disabled by the active tool policy"}


def test_mirrored_call_reaches_the_registry_with_clean_params(monkeypatch) -> None:
    """An MCP call is forwarded to the agent tool, minus nulls and undeclared keys."""
    mod = _import_mcp_server()
    recorder = _RecordingRegistry()
    monkeypatch.setattr(mod, "_registry", recorder)

    tool = _mcp_tools()["prediction_market"]
    result = asyncio.run(
        tool.run(
            {
                "mode": "search",
                "query": "fed rate cut",
                "status": None,
                "not_a_declared_arg": "drop me",
            }
        )
    )

    assert recorder.calls == [
        ("prediction_market", {"mode": "search", "query": "fed rate cut"})
    ]
    assert result.content[0].text == '{"status": "ok"}'


def test_mirrored_tool_round_trips_over_a_real_mcp_session(monkeypatch) -> None:
    """A protocol-level call_tool must reach the tool and wrap the JSON envelope.

    Uses fastmcp's in-memory client transport, so this exercises the same
    request path an OpenClaw / Claude Desktop client uses — without a socket
    and without a network call (the registry is a fake).
    """
    from fastmcp import Client

    mod = _import_mcp_server()
    recorder = _RecordingRegistry()
    monkeypatch.setattr(mod, "_registry", recorder)

    async def _call() -> Any:
        async with Client(mod.mcp) as client:
            return await client.call_tool(
                "research_papers", {"mode": "search", "query": "momentum crash"}
            )

    result = asyncio.run(_call())

    assert recorder.calls == [
        ("research_papers", {"mode": "search", "query": "momentum crash"})
    ]
    assert result.content[0].text == '{"status": "ok"}'
    assert result.structured_content == {"result": '{"status": "ok"}'}


def test_one_broken_tool_module_costs_only_its_own_tool(monkeypatch, caplog) -> None:
    """A broken tool module must not take the other mirrored tools down with it.

    Regression: importing every class in one ``from ... import`` block made a
    single SyntaxError / missing optional dependency raise out of
    ``_mirrored_tool_classes()``, so the MCP surface silently lost all of the
    mirrored tools instead of one.

    The expected survivor set is derived from ``_MIRRORED_TOOL_SOURCES`` rather
    than written out: this asserts the isolation property, and pinning the
    membership here would just fail every time a tool joins the surface,
    training the next reader to edit the number instead of the behaviour.
    """
    mod = _import_mcp_server()

    def _explode(module_path: str):
        if module_path.endswith("research_papers_tool"):
            raise ImportError("simulated broken module")
        return importlib.import_module(module_path)

    monkeypatch.setattr(mod, "import_module", _explode)

    with caplog.at_level("ERROR"):
        surviving = {cls.name for cls in mod._mirrored_tool_classes()}

    expected = {
        getattr(importlib.import_module(path), cls).name
        for path, cls in mod._MIRRORED_TOOL_SOURCES
        if not path.endswith("research_papers_tool")
    }
    assert expected, "no mirrored tools to isolate — the source list is empty"
    assert surviving == expected, (
        f"one broken module took down more than its own tool: "
        f"survivors={sorted(surviving)}, expected={sorted(expected)}"
    )
    assert any("research_papers_tool" in record.message for record in caplog.records)


def test_mirrored_call_params_filter() -> None:
    """The parameter filter keeps declared, non-null arguments only."""
    mod = _import_mcp_server()
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "integer"}},
    }

    assert mod._mirrored_call_params(schema, {"a": "x", "b": 0, "c": 1, "d": None}) == {
        "a": "x",
        "b": 0,
    }


def test_wire_tool_result_scrubs_both_mcp_representations(monkeypatch):
    from fastmcp import Client

    mod = _import_mcp_server()
    recorder = _RecordingRegistry()
    monkeypatch.setattr(recorder, "execute", lambda *_: '{"api_key":"fixture-private","count":3}')
    monkeypatch.setattr(mod, "_registry", recorder)

    async def call():
        async with Client(mod.mcp) as client:
            return await client.call_tool("research_papers", {"mode": "search", "query": "test"})

    result = asyncio.run(call())
    for text in (result.content[0].text, result.structured_content["result"]):
        assert json.loads(text) == {"api_key": "[redacted]", "count": 3}


def test_mcp_project_write_takes_only_adapt_and_refresh_evidence() -> None:
    """The MCP project_write cannot save, link, attach, enable, disable or scan."""
    import json

    import mcp_server

    for action in ("save", "link", "attach", "detach", "enable", "disable", "scan"):
        reply = json.loads(mcp_server.project_write(action=action, id="idea_000000000001"))
        assert reply["status"] == "error" and "adapt or refresh_evidence" in reply["error"], action
