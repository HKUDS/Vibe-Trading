"""Comprehensive tests for EnvConfig schema and accessor singleton.

Covers:
- Default values for every sub-model
- Type coercion (int, float, bool)
- Validation errors on bad input
- Environment variable override
- API key alias resolution
- Singleton caching and reset
- Thread safety
- _parse_bool utility
- get_env_or utility
- get_env_value utility
- _parse_env_bool (EnvBool BeforeValidator)
"""

from __future__ import annotations

import concurrent.futures
from typing import Optional

import pytest
from pydantic import Field, ValidationError

from src.config.accessor import (
    _parse_bool,
    get_env_config,
    get_env_or,
    get_env_value,
    reset_env_config,
)
from src.config.limits import MAX_WAIT_SECONDS
from src.config.env_schema import (
    APIConfig,
    AgentTuningConfig,
    DataConfig,
    EnvConfig,
    LLMConfig,
    PathConfig,
    SwarmConfig,
    _parse_env_bool,
    _EnvBase,
)


# ---------------------------------------------------------------------------
# Fixture: reset singleton + clean env before each test
# ---------------------------------------------------------------------------

# All env-var aliases used by EnvConfig sub-models.
_ALL_ALIASES: list[str] = []
for _model in (LLMConfig, DataConfig, APIConfig, SwarmConfig, AgentTuningConfig, PathConfig):
    for _info in _model.model_fields.values():
        if _info.alias:
            _ALL_ALIASES.append(_info.alias)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove all EnvConfig-related env vars and reset the singleton."""
    for alias in _ALL_ALIASES:
        monkeypatch.delenv(alias, raising=False)
    reset_env_config()
    yield  # type: ignore[misc]
    reset_env_config()


# ===================================================================
# TestEnvConfigDefaults — every sub-model's defaults
# ===================================================================


@pytest.mark.parametrize("value", ["0", "-1"])
def test_session_iteration_cap_rejects_nonpositive_values(monkeypatch, value: str) -> None:
    """A nonpositive cap must not silently become an unlimited loop."""
    monkeypatch.setenv("VIBE_TRADING_AGENT_MAX_ITERATIONS", value)
    with pytest.raises(ValidationError):
        get_env_config()


@pytest.mark.parametrize("value", ["2.5", "invalid"])
def test_session_iteration_cap_uses_safe_default_for_malformed_env(monkeypatch, value: str) -> None:
    """Unparseable env values follow the shared numeric-default contract."""
    monkeypatch.setenv("VIBE_TRADING_AGENT_MAX_ITERATIONS", value)
    assert get_env_config().agent_tuning.vibe_trading_agent_max_iterations == 50


class TestEnvConfigDefaults:
    """Verify every field defaults correctly when no env vars are set."""

    def test_llm_defaults(self) -> None:
        c = EnvConfig()
        assert c.llm.langchain_provider == "openai"
        assert c.llm.langchain_model_name == ""
        assert c.llm.langchain_temperature == 0.0
        assert c.llm.timeout_seconds == 120
        assert c.llm.vibe_trading_disable_http_proxy is False
        assert c.llm.max_retries == 2
        assert c.llm.langchain_reasoning_effort == ""
        assert c.llm.langchain_use_responses_api is None
        assert c.llm.vibe_trading_deepseek_adapter == "auto"
        assert c.llm.moonshot_user_agent == ""
        assert c.llm.openai_codex_base_url == "https://chatgpt.com/backend-api/codex/responses"

    def test_llm_responses_api_reads_boolean_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LANGCHAIN_USE_RESPONSES_API", "true")
        reset_env_config()

        assert EnvConfig().llm.langchain_use_responses_api is True

        monkeypatch.setenv("LANGCHAIN_USE_RESPONSES_API", "false")
        reset_env_config()

        assert EnvConfig().llm.langchain_use_responses_api is False

    @pytest.mark.parametrize("value", ["TRUE", "yes", "1", "on"])
    def test_llm_responses_api_requires_literal_true(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("LANGCHAIN_USE_RESPONSES_API", value)
        reset_env_config()

        assert EnvConfig().llm.langchain_use_responses_api is False

    def test_data_defaults(self) -> None:
        c = EnvConfig()
        assert c.data.tushare_token == ""
        assert c.data.ccxt_exchange == "binance"
        assert c.data.ccxt_timeout_ms == 15000
        assert c.data.ccxt_fetch_budget_s == 60.0
        assert c.data.futu_host == "127.0.0.1"
        assert c.data.futu_port == 11111
        assert c.data.finnhub_api_key == ""
        assert c.data.alphavantage_api_key == ""
        assert c.data.tiingo_api_key == ""
        assert c.data.fmp_api_key == ""
        assert c.data.gildata_token == ""
        assert c.data.gildata_base_url.endswith("aidata-assistant-srv-rawapi")
        assert c.data.gildata_srv_tool_url == ""
        assert c.data.fred_api_key == ""
        assert c.data.vibe_trading_iwencai_key == ""
        assert c.data.vibe_trading_sec_ua == ""
        assert c.data.vibe_trading_data_cache is False
        assert c.data.vibe_trading_data_cache_root == ""
        assert c.data.aliyun_iqs_api_key == ""
        assert c.data.longbridge_app_key == ""
        assert c.data.longbridge_app_secret == ""
        assert c.data.longbridge_access_token == ""
        # Per-market source-order overrides default to unset (default chains).
        # Derived from the chains, not hand-listed: the hand-written list here
        # and the field block it guarded both missed uk_equity for as long as
        # that market existed, so a new market shipped without its typed field.
        from backtest.loaders.registry import FALLBACK_CHAINS

        for market in FALLBACK_CHAINS:
            field = f"market_data_order_{market}"
            assert hasattr(c.data, field), f"{field} missing from EnvConfig.data"
            assert getattr(c.data, field) == ""

    def test_api_defaults(self) -> None:
        c = EnvConfig()
        assert c.api.api_auth_key == ""
        assert c.api.vibe_trading_api_key == ""
        assert c.api.cors_origins == ""
        assert c.api.api_allowed_hosts == ""
        assert c.api.enable_session_runtime is True
        assert c.api.vibe_trading_trust_docker_loopback is False
        assert c.api.vibe_trading_enable_shell_tools is False
        assert c.api.vibe_trading_allowed_file_roots == ""
        assert c.api.vibe_trading_allowed_write_roots == ""
        assert c.api.vibe_trading_allowed_run_roots == ""

    def test_swarm_defaults(self) -> None:
        c = EnvConfig()
        assert c.swarm.swarm_max_workers == 4
        assert c.swarm.swarm_handoff_max_file_bytes == 64 * 1024 * 1024
        assert c.swarm.swarm_heartbeat_interval_s == 3.0

    def test_agent_tuning_defaults(self) -> None:
        c = EnvConfig()
        assert not hasattr(c.agent_tuning, "token_threshold")
        assert c.agent_tuning.vibe_trading_agent_max_iterations == 50
        assert c.agent_tuning.vt_heartbeat_interval_s == 3.0
        assert c.agent_tuning.vt_reasoning_delta_min_interval_s == 1.0
        assert c.agent_tuning.vt_stream_retry_delay_s == 1.0
        assert c.agent_tuning.vibe_trading_tool_timeout_seconds == 1800.0
        assert c.agent_tuning.vibe_trading_goal_max_continuations == 3
        assert c.agent_tuning.vibe_trading_sse_timeout == 90
        assert c.agent_tuning.content_filter_warning_threshold == 0.05
        assert c.agent_tuning.vibe_trading_enable_advisory is False
        assert c.agent_tuning.vibe_trading_enable_scheduler is True
        assert c.agent_tuning.vibe_contextual_identity_constraints is True
        assert c.agent_tuning.vibe_trading_scheduler_max_consecutive_failures == 3
        assert c.agent_tuning.vibe_trading_scheduler_retry_base_delay_ms == 60_000
        assert c.agent_tuning.vibe_trading_scheduler_retry_max_delay_ms == 3_600_000
        assert c.agent_tuning.vibe_trading_channels_auto_start is False
        assert c.agent_tuning.vibe_trading_disable_bottleneck is False
        assert c.agent_tuning.vibe_trading_bench_workers == 0
        assert c.agent_tuning.vibe_trading_search_backends == ""
        assert c.agent_tuning.vibe_trading_search_bing_fallback is True

    def test_path_defaults(self) -> None:
        c = EnvConfig()
        assert c.paths.vibe_trading_hypotheses_path == ""
        assert c.paths.vibe_trading_goal_db_path == ""
        assert c.paths.vibe_trading_swarm_agent_config == ""
        assert c.paths.allow_session_mcp_servers is False


# ===================================================================
# TestEnvConfigTypeCoercion
# ===================================================================


class TestEnvConfigTypeCoercion:
    """Verify env-var strings are coerced to the correct Python types."""

    def test_int_coercion(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TIMEOUT_SECONDS", "300")
        c = EnvConfig()
        assert c.llm.timeout_seconds == 300
        assert isinstance(c.llm.timeout_seconds, int)

    def test_float_coercion(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LANGCHAIN_TEMPERATURE", "0.5")
        c = EnvConfig()
        assert c.llm.langchain_temperature == 0.5
        assert isinstance(c.llm.langchain_temperature, float)

    def test_invalid_int_falls_back_to_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TIMEOUT_SECONDS", "not_a_number")
        c = EnvConfig()
        assert c.llm.timeout_seconds == 120

    def test_deprecated_token_threshold_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TOKEN_THRESHOLD", "abc")
        c = EnvConfig()
        assert not hasattr(c.agent_tuning, "token_threshold")

    @pytest.mark.parametrize("value", ["not_a_number", "", "1.5", "NaN", "Infinity"])
    def test_invalid_optional_int_falls_back_to_default(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", value)
        c = EnvConfig()
        assert c.llm.anthropic_max_tokens == 16384

    def test_valid_optional_int_is_coerced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "4096")
        c = EnvConfig()
        assert c.llm.anthropic_max_tokens == 4096
        assert isinstance(c.llm.anthropic_max_tokens, int)

    @pytest.mark.parametrize("value", ["0", "-1"])
    def test_optional_int_still_enforces_its_positive_constraint(self, monkeypatch, value) -> None:
        monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", value)
        with pytest.raises(ValidationError):
            LLMConfig()

    @pytest.mark.parametrize("field", ["anthropic_max_tokens", "ANTHROPIC_MAX_TOKENS"])
    @pytest.mark.parametrize("value", [None, 4096])
    def test_explicit_optional_value_wins_over_environment(self, monkeypatch, field, value) -> None:
        monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "8192")
        assert LLMConfig(**{field: value}).anthropic_max_tokens == value

    def test_invalid_explicit_optional_value_is_not_silently_defaulted(self, monkeypatch) -> None:
        monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "8192")
        with pytest.raises(ValidationError):
            LLMConfig(anthropic_max_tokens="invalid")

    @pytest.mark.parametrize("raw,expected", [("", None), ("invalid", None), ("0", 0.0), ("2.5", 2.5)])
    def test_typing_optional_float_environment_coercion(self, monkeypatch, raw, expected) -> None:
        class OptionalFloatConfig(_EnvBase):
            value: Optional[float] = Field(alias="LANGCHAIN_TEMPERATURE", default=None)

        monkeypatch.setenv("LANGCHAIN_TEMPERATURE", raw)
        assert OptionalFloatConfig().value == expected

    def test_bool_coercion_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VIBE_TRADING_DATA_CACHE", "true")
        c = EnvConfig()
        assert c.data.vibe_trading_data_cache is True

    def test_bool_false_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENABLE_SESSION_RUNTIME", "false")
        c = EnvConfig()
        assert c.api.enable_session_runtime is False

    def test_float_swarm_heartbeat(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SWARM_HEARTBEAT_INTERVAL_S", "5.5")
        c = EnvConfig()
        assert c.swarm.swarm_heartbeat_interval_s == 5.5

    def test_scheduler_retry_int_coercion(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VIBE_TRADING_SCHEDULER_MAX_CONSECUTIVE_FAILURES", "5")
        monkeypatch.setenv("VIBE_TRADING_SCHEDULER_RETRY_BASE_DELAY_MS", "2500")
        monkeypatch.setenv("VIBE_TRADING_SCHEDULER_RETRY_MAX_DELAY_MS", "10000")

        tuning = EnvConfig().agent_tuning

        assert tuning.vibe_trading_scheduler_max_consecutive_failures == 5
        assert tuning.vibe_trading_scheduler_retry_base_delay_ms == 2500
        assert tuning.vibe_trading_scheduler_retry_max_delay_ms == 10000

    def test_contextual_identity_constraints_can_be_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VIBE_CONTEXTUAL_IDENTITY_CONSTRAINTS", "false")

        assert EnvConfig().agent_tuning.vibe_contextual_identity_constraints is False


# ===================================================================
# TestEnvConfigOverride
# ===================================================================


class TestEnvConfigOverride:
    """Verify env vars override defaults and reset restores them."""

    def test_longbridge_credentials_read_from_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LONGBRIDGE_APP_KEY", "app-key")
        monkeypatch.setenv("LONGBRIDGE_APP_SECRET", "app-secret")
        monkeypatch.setenv("LONGBRIDGE_ACCESS_TOKEN", "access-token")

        data = EnvConfig().data

        assert data.longbridge_app_key == "app-key"
        assert data.longbridge_app_secret == "app-secret"
        assert data.longbridge_access_token == "access-token"

    def test_env_override_and_reset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LANGCHAIN_PROVIDER", "deepseek")
        monkeypatch.setenv("TIMEOUT_SECONDS", "60")
        monkeypatch.setenv("TUSHARE_TOKEN", "test_token_123")

        c = EnvConfig()
        assert c.llm.langchain_provider == "deepseek"
        assert c.llm.timeout_seconds == 60
        assert c.data.tushare_token == "test_token_123"

        # Remove env vars and create a new config → defaults restored.
        monkeypatch.delenv("LANGCHAIN_PROVIDER")
        monkeypatch.delenv("TIMEOUT_SECONDS")
        monkeypatch.delenv("TUSHARE_TOKEN")

        c2 = EnvConfig()
        assert c2.llm.langchain_provider == "openai"
        assert c2.llm.timeout_seconds == 120
        assert c2.data.tushare_token == ""

    def test_multiple_overrides_simultaneously(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SWARM_MAX_WORKERS", "8")
        monkeypatch.setenv("CCXT_EXCHANGE", "okx")
        monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")

        c = EnvConfig()
        assert c.swarm.swarm_max_workers == 8
        assert c.data.ccxt_exchange == "okx"
        assert c.api.cors_origins == "http://localhost:3000"


# ===================================================================
# TestAPIKeyAlias
# ===================================================================


class TestAPIKeyAlias:
    """Verify VIBE_TRADING_API_KEY → api_auth_key alias resolution."""

    def test_vibe_trading_api_key_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VIBE_TRADING_API_KEY", "secret")
        c = EnvConfig()
        assert c.api.api_auth_key == "secret"
        assert c.api.vibe_trading_api_key == "secret"

    def test_both_keys_explicit_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VIBE_TRADING_API_KEY", "secret")
        monkeypatch.setenv("API_AUTH_KEY", "other")
        c = EnvConfig()
        assert c.api.api_auth_key == "other"

    def test_api_auth_key_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("API_AUTH_KEY", "other")
        c = EnvConfig()
        assert c.api.api_auth_key == "other"

    def test_neither_key_set(self) -> None:
        c = EnvConfig()
        assert c.api.api_auth_key == ""
        assert c.api.vibe_trading_api_key == ""


# ===================================================================
# TestSingletonBehavior
# ===================================================================


class TestSingletonBehavior:
    """Verify get_env_config / reset_env_config singleton semantics."""

    def test_cached_instance(self) -> None:
        c1 = get_env_config()
        c2 = get_env_config()
        assert c1 is c2

    def test_reset_creates_new_instance(self) -> None:
        c1 = get_env_config()
        reset_env_config()
        c3 = get_env_config()
        assert c3 is not c1

    def test_reset_picks_up_new_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        c1 = get_env_config()
        assert c1.llm.timeout_seconds == 120

        monkeypatch.setenv("TIMEOUT_SECONDS", "999")
        reset_env_config()

        c2 = get_env_config()
        assert c2.llm.timeout_seconds == 999
        assert c2 is not c1


# ===================================================================
# TestThreadSafety
# ===================================================================


class TestThreadSafety:
    """Verify concurrent access to get_env_config is safe."""

    def test_concurrent_access_returns_same_instance(self) -> None:
        results: list[EnvConfig] = []

        def _fetch() -> None:
            results.append(get_env_config())

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(_fetch) for _ in range(10)]
            concurrent.futures.wait(futures)

        # All threads got an instance (no exception).
        assert len(results) == 10
        # All are the same object (singleton).
        assert all(r is results[0] for r in results)

    def test_concurrent_reset_and_read(self) -> None:
        """Interleaved reset + read must not raise."""
        errors: list[Exception] = []

        def _worker(i: int) -> None:
            try:
                if i % 3 == 0:
                    reset_env_config()
                else:
                    get_env_config()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(_worker, i) for i in range(30)]
            concurrent.futures.wait(futures)

        assert errors == []


# ===================================================================
# TestParseBool — accessor._parse_bool
# ===================================================================


class TestParseBool:
    """Verify the unified boolean parser from accessor.py."""

    @pytest.mark.parametrize(
        "value",
        ["1", "true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"],
    )
    def test_truthy(self, value: str) -> None:
        assert _parse_bool(value) is True

    @pytest.mark.parametrize(
        "value",
        [
            "0", "false", "False", "FALSE",
            "no", "No", "NO",
            "off", "Off", "OFF",
            "", "random", "2", "maybe",
        ],
    )
    def test_falsy(self, value: str) -> None:
        assert _parse_bool(value) is False

    def test_none_returns_false(self) -> None:
        assert _parse_bool(None) is False


# ===================================================================
# TestParseEnvBool — env_schema._parse_env_bool
# ===================================================================


class TestParseEnvBool:
    """Verify the Pydantic BeforeValidator for EnvBool fields."""

    @pytest.mark.parametrize(
        "value",
        ["1", "true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"],
    )
    def test_truthy_strings(self, value: str) -> None:
        assert _parse_env_bool(value) is True

    @pytest.mark.parametrize(
        "value",
        ["0", "false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF", ""],
    )
    def test_falsy_strings(self, value: str) -> None:
        assert _parse_env_bool(value) is False

    def test_non_string_passthrough(self) -> None:
        """Non-string values pass through for Pydantic's built-in coercion."""
        assert _parse_env_bool(True) is True
        assert _parse_env_bool(False) is False
        assert _parse_env_bool(1) == 1
        assert _parse_env_bool(None) is None

    def test_unrecognized_string_passthrough(self) -> None:
        """Unrecognized strings pass through (Pydantic will reject them)."""
        result = _parse_env_bool("random")
        assert result == "random"


# ===================================================================
# TestGetEnvOr
# ===================================================================


class TestGetEnvOr:
    """Verify the env-var fallback helper."""

    def test_primary_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PRIMARY", "primary_val")
        monkeypatch.setenv("FALLBACK", "fallback_val")
        assert get_env_or("PRIMARY", "FALLBACK", "default") == "primary_val"

    def test_fallback_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PRIMARY", raising=False)
        monkeypatch.setenv("FALLBACK", "fallback_val")
        assert get_env_or("PRIMARY", "FALLBACK", "default") == "fallback_val"

    def test_neither_set_returns_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PRIMARY", raising=False)
        monkeypatch.delenv("FALLBACK", raising=False)
        assert get_env_or("PRIMARY", "FALLBACK", "default") == "default"

    def test_empty_primary_falls_to_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PRIMARY", "")
        monkeypatch.setenv("FALLBACK", "fb")
        assert get_env_or("PRIMARY", "FALLBACK", "default") == "fb"

    def test_empty_both_returns_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PRIMARY", "")
        monkeypatch.setenv("FALLBACK", "")
        assert get_env_or("PRIMARY", "FALLBACK", "default") == "default"


class TestGetEnvValue:
    """Verify dynamic registry keys still go through the config layer."""

    def test_reads_configured_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DYNAMIC_PROVIDER_API_KEY", "secret")
        assert get_env_value("DYNAMIC_PROVIDER_API_KEY") == "secret"

    def test_returns_default_for_missing_value(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("DYNAMIC_PROVIDER_API_KEY", raising=False)
        assert get_env_value("DYNAMIC_PROVIDER_API_KEY", "fallback") == "fallback"

    def test_optional_default_preserves_missing_empty_and_fresh_values(self, monkeypatch) -> None:
        monkeypatch.delenv("PROCESSOR_ARCHITECTURE", raising=False)
        assert get_env_value("PROCESSOR_ARCHITECTURE", None) is None
        monkeypatch.setenv("PROCESSOR_ARCHITECTURE", "")
        assert get_env_value("PROCESSOR_ARCHITECTURE", None) == ""
        monkeypatch.setenv("PROCESSOR_ARCHITECTURE", "ARM64")
        assert get_env_value("PROCESSOR_ARCHITECTURE", None) == "ARM64"


# ===================================================================
# TestSubModelDirectConstruction
# ===================================================================


class TestSubModelDirectConstruction:
    """Verify sub-models can be constructed directly with kwargs."""

    def test_llm_config_direct(self) -> None:
        cfg = LLMConfig(langchain_provider="anthropic", timeout_seconds=60)
        assert cfg.langchain_provider == "anthropic"
        assert cfg.timeout_seconds == 60

    def test_data_config_direct(self) -> None:
        cfg = DataConfig(tushare_token="my_token", ccxt_exchange="okx")
        assert cfg.tushare_token == "my_token"
        assert cfg.ccxt_exchange == "okx"

    def test_swarm_config_direct(self) -> None:
        cfg = SwarmConfig(swarm_max_workers=16)
        assert cfg.swarm_max_workers == 16

    def test_extra_fields_ignored(self) -> None:
        cfg = LLMConfig(unknown_field="ignored")
        assert not hasattr(cfg, "unknown_field")


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "1e400", "1e300", str(MAX_WAIT_SECONDS + 1)])
def test_unusable_timeouts_use_finite_defaults(monkeypatch, raw):
    from src.tools.backtest_tool import _backtest_timeout_seconds

    for name in ("TOOL", "LLM", "RUN_STALL", "HOOK"):
        monkeypatch.setenv(f"VIBE_TRADING_{name}_TIMEOUT_SECONDS", raw)
    tuning = get_env_config().agent_tuning
    assert tuning.vibe_trading_tool_timeout_seconds == _backtest_timeout_seconds() == 1800
    assert tuning.vibe_trading_llm_timeout_seconds == 300
    assert tuning.vibe_trading_run_stall_timeout_seconds == 1800
    assert APIConfig().vibe_trading_hook_timeout_seconds == 10


@pytest.mark.parametrize("seconds", [0, 0.25, MAX_WAIT_SECONDS])
def test_representable_tool_waits_keep_their_semantics(monkeypatch, seconds):
    from src.tools.backtest_tool import _backtest_timeout_seconds

    monkeypatch.setenv("VIBE_TRADING_TOOL_TIMEOUT_SECONDS", str(seconds))
    assert _backtest_timeout_seconds() == (seconds or None)


def test_integer_timeout_overflow_uses_defaults(monkeypatch):
    monkeypatch.setenv("TIMEOUT_SECONDS", str(MAX_WAIT_SECONDS + 1))
    monkeypatch.setenv("VIBE_LIVE_AUTHORIZE_TIMEOUT_SECONDS", "9" * 400)
    assert get_env_config().llm.timeout_seconds == 120
    assert get_env_config().agent_tuning.vibe_live_authorize_timeout_s == 300
