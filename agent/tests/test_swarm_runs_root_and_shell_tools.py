"""Regression tests for P03-A (run-root / store single source of truth) and
P03-B (MCP swarm wrapper must thread include_shell_tools; the filtered
registry must not silently drop a requested tool).

P03-A: the swarm store location and the run-dir sandbox allow-list were each
derived independently as ``<agent_root>/.swarm/runs``. A packaging layout
where the two anchors resolved differently put every worker run_dir outside
the allow-list with no error. They now share ``swarm_runs_root()``.

P03-B: ``mcp_server.run_desk`` called ``start_run`` without
``include_shell_tools``, so stdio MCP swarm workers silently lost ``bash`` and
could not execute their own scripts.
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import logging

from src.run_store.store import swarm_runs_root
from src.tools import build_filtered_registry, path_utils


# ---- P03-A: single source of truth -----------------------------------------
def test_swarm_runs_root_is_an_allowed_run_root():
    """Whatever swarm_runs_root() returns MUST be inside the sandbox
    allow-list, otherwise every worker run_dir is rejected."""
    allowed = {p.resolve() for p in path_utils._allowed_run_roots(roots=ToolPolicy.from_config(get_env_config()).file_roots)}
    assert swarm_runs_root().resolve() in allowed


def test_default_run_roots_uses_single_source():
    roots = ToolPolicy.from_config(get_env_config()).file_roots
    assert swarm_runs_root() in path_utils._default_run_roots(roots)


def test_swarm_runs_root_stable_and_swarm_scoped():
    root = swarm_runs_root()
    assert root == swarm_runs_root()  # deterministic
    assert root.name == "runs" and root.parent.name == "swarm"


# ---- P03-B: filtered registry must keep / not silently drop tools ----------
def test_filtered_registry_keeps_bash_when_shell_enabled():
    reg = build_filtered_registry(["bash", "read_file", "write_file", "load_skill"], include_shell_tools=True, policy=ToolPolicy.from_config(get_env_config()))
    assert "bash" in reg.tool_names


def test_filtered_registry_warns_when_requested_tool_dropped(caplog):
    with caplog.at_level(logging.WARNING):
        reg = build_filtered_registry(["bash", "read_file", "write_file"], include_shell_tools=False, policy=ToolPolicy.from_config(get_env_config()))
    assert "bash" not in reg.tool_names
    assert any("bash" in r.message and r.levelno >= logging.WARNING for r in caplog.records), (
        "dropping a requested tool must be logged, not silent"
    )


# ---- P03-B: include_shell_tools propagates to the worker -------------------
