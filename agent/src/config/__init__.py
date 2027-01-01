"""Agent configuration helpers for MCP client integration."""

from importlib import import_module

from src.config.paths import get_config_path, get_data_dir, get_runtime_root


def __getattr__(name: str):
    """Resolve config model and loader exports only when requested.

    Args:
        name: Public package attribute.

    Returns:
        The original class or function.

    Raises:
        AttributeError: If the package does not export the name.
    """
    if name not in __all__:
        raise AttributeError(name)
    module = "schema" if name in {"AgentConfig", "MCPServerConfig"} else "loader"
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "AgentConfig",
    "MCPServerConfig",
    "get_config_path",
    "get_data_dir",
    "get_runtime_root",
    "load_agent_config",
    "load_runtime_agent_config",
    "load_swarm_agent_config",
    "merge_agent_config_overrides",
    "sanitize_session_overrides",
]
