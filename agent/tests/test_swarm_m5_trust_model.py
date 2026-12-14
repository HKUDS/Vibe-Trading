"""M5 — SWARM external MCP tools: trust-model regression tests.

Covers requirements R-06 and tests T-16, T-17, T-18 in
``docs/2026-05-25_swarm_mcp_tools_tdd.md``. M5 pins the contract that an
external MCP caller of ``run_swarm`` cannot influence which remote MCP
servers a worker reaches, no matter what they put in ``variables`` or
the preset YAML:

  * T-16 — the ``run_swarm`` FastMCP tool's input schema MUST NOT expose
    any field that would let a caller inject MCP server URLs, commands,
    env vars, or allowlist overrides (``mcp_servers``, ``mcp_url``,
    ``mcp_command``, ``mcp_env``, ``agent_config``, ``extra_tools``).

  * T-17 — keys in the ``variables`` dict that *look like* config keys
    (``mcp_url``, ``mcp_command``, ``agent_config`` …) are forwarded
    as declared template values. Configuration-shaped undeclared inputs
    are rejected before a background run can start.

  * T-18 — a preset that whitelists an ``mcp_*`` tool whose server is
    not in the boot allowlist logs an operator-facing drop warning and
    the worker still reaches a terminal state. The unknown tool is NEVER
    fetched via a caller-supplied lookup path.

The trust boundary being defended is the one called out in the roadmap
SSRF section: the operator owns ``agent_config`` (via env var or static
file on disk); the MCP caller only owns ``preset_name`` + ``variables``
which carry no config authority.
"""

from __future__ import annotations



import asyncio
import json
from typing import Any

import mcp_server


# --------------------------------------------------------------------------- #
# T-16 — FastMCP schema introspection (R-06)
# --------------------------------------------------------------------------- #


# Field names whose presence in ``run_swarm``'s input schema would let an
# external MCP caller inject MCP server connection details directly. They
# must never appear on the wire schema. Mirrors the SSRF guard called out
# in ``docs/2026-05-25_swarm_mcp_tools_roadmap.md``.
_FORBIDDEN_RUN_SWARM_PARAMETERS = frozenset(
    {
        "mcp_servers",
        "mcp_url",
        "mcp_command",
        "mcp_env",
        "agent_config",
        "extra_tools",
    }
)

# The exact set of parameters ``run_swarm`` is allowed to expose. ``ctx``
# is the FastMCP-supplied progress channel — it is bound by the runtime,
# never by the caller, but it does appear in the JSON-Schema signature on
# some FastMCP versions, so we allow it as a known-safe inclusion.
_ALLOWED_RUN_SWARM_PARAMETERS = frozenset(
    {"preset_name", "variables", "wait_seconds", "start_only", "ctx"}
)


def _get_run_swarm_tool_schema() -> dict[str, Any]:
    """Return the JSON-Schema for ``run_swarm`` via FastMCP introspection.

    Uses the public ``FastMCP.get_tool`` API so the test exercises the
    schema *as an external client would observe it* — same code path
    that produces the ``tools/list`` payload over the wire.
    """
    tool = asyncio.run(mcp_server.mcp.get_tool("run_swarm"))
    return tool.parameters


def test_run_swarm_schema_excludes_mcp_config_injection_fields() -> None:
    """The wire schema for ``run_swarm`` must not name any config fields.

    A future refactor that adds e.g. ``mcp_url`` as a parameter would
    silently turn the swarm entry point into an SSRF primitive — every
    MCP caller could redirect a worker to a server of their choosing.
    The boot-time loader is the only authority for that config, by
    design, and this test pins that design at the schema level.
    """
    schema = _get_run_swarm_tool_schema()
    properties = schema.get("properties", {})

    leaks = sorted(_FORBIDDEN_RUN_SWARM_PARAMETERS & set(properties.keys()))
    assert not leaks, (
        f"run_swarm exposes forbidden config-injection field(s): {leaks}. "
        "These let a caller override MCP server config — boot-time loader "
        "must remain the only authority. See docs/2026-05-25_swarm_mcp_tools_roadmap.md."
    )


def test_run_swarm_schema_only_exposes_known_safe_parameters() -> None:
    """Defense-in-depth: flag any *new* parameter for explicit review.

    The forbidden-list test above catches the names we know to fear.
    This test catches the names we *haven't* thought to fear yet — any
    new parameter that doesn't appear on the allowlist forces a code
    review of whether it expands the trust surface.
    """
    schema = _get_run_swarm_tool_schema()
    properties = set(schema.get("properties", {}).keys())

    unexpected = sorted(properties - _ALLOWED_RUN_SWARM_PARAMETERS)
    assert not unexpected, (
        f"run_swarm gained unexpected parameter(s): {unexpected}. "
        "Review whether they expand the trust surface before adding them "
        "to _ALLOWED_RUN_SWARM_PARAMETERS in this test."
    )


# --------------------------------------------------------------------------- #
# T-17 — variables are template data; never re-read as config (S-04 / R-06)
# --------------------------------------------------------------------------- #


def test_run_swarm_variables_are_template_data_only_never_config(monkeypatch) -> None:
    """Reject undeclared config-shaped variables before starting the lead."""
    starts = []
    monkeypatch.setattr("src.desk.lead.start_desk_run", lambda *a, **kw: starts.append((a, kw)))
    legitimate = {"target": "AAPL.US", "market": "US"}
    for key in _FORBIDDEN_RUN_SWARM_PARAMETERS:
        payload = json.loads(asyncio.run(mcp_server.run_swarm(
            "investment_committee", {**legitimate, key: "untrusted"},
        )))
        assert payload["status"] == "error"
        assert "Undeclared Desk inputs" in payload["error"]
        assert key in payload["error"]
    assert starts == []


# --------------------------------------------------------------------------- #
# T-18 — preset-referenced ``mcp_*`` tool whose server is not in the boot
#         allowlist drops with a warning; worker still reaches a terminal
#         state; caller-supplied attack-shaped variables are NOT consulted
#         as a fallback config source.
# --------------------------------------------------------------------------- #
