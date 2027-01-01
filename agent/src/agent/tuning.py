"""Tuning and configuration helpers for the agent loop."""


def _override(name: str):
    """Return a monkeypatched module-level override if present."""
    return globals().get(name)


def _setting(override_name: str, config_name: str):
    override = _override(override_name)
    if override is not None:
        return override
    from src.config.accessor import get_env_config

    return getattr(get_env_config().agent_tuning, config_name)


def _heartbeat_interval_s() -> float:
    return _setting("HEARTBEAT_INTERVAL_S", "vt_heartbeat_interval_s")


def _reasoning_delta_min_interval_s() -> float:
    return _setting("REASONING_DELTA_MIN_INTERVAL_S", "vt_reasoning_delta_min_interval_s")


def _stream_retry_delay_s() -> float:
    return _setting("STREAM_RETRY_DELAY_S", "vt_stream_retry_delay_s")


def _stream_retry_max_delay_s() -> float:
    return _setting("STREAM_RETRY_MAX_DELAY_S", "vt_stream_retry_max_delay_s")


def _stream_retry_backoff_s(streak: int) -> float:
    """Return the capped exponential delay for the one-based failure streak."""
    ceiling = min(
        _stream_retry_delay_s() * (2 ** min(max(streak, 1) - 1, 62)),
        _stream_retry_max_delay_s(),
    )
    return max(ceiling, 0.0)


def _tool_timeout_seconds() -> float:
    return _setting("TOOL_TIMEOUT_SECONDS", "vibe_trading_tool_timeout_seconds")


def _llm_timeout_seconds() -> float:
    """Return the per-call LLM timeout in seconds (0/negative disables)."""
    return _setting("LLM_TIMEOUT_SECONDS", "vibe_trading_llm_timeout_seconds")


def _goal_max_continuations() -> int:
    return _setting("GOAL_MAX_CONTINUATIONS", "vibe_trading_goal_max_continuations")


def _stall_timeout_seconds() -> float:
    """Return the run-stall watchdog timeout in seconds (0/negative disables)."""
    return _setting("STALL_TIMEOUT_SECONDS", "vibe_trading_run_stall_timeout_seconds")
