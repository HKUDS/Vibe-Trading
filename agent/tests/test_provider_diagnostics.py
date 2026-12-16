"""Provider capability and diagnostic regression tests."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config

from src.providers.adapters import openai as openai_adapter

from src.providers import settings as _provider_configuration

import json

import pytest
import os
from unittest.mock import patch

from src.providers.registry import get_provider_capabilities, provider_names
from src.providers.llm import build_llm
from src.providers.diagnostics import provider_diagnostics
from src.providers.settings import get_llm_credentials, resolve_config


def test_provider_diagnostics_redacts_secrets_and_proxy_values() -> None:
    """Doctor output must be useful without leaking keys or proxy credentials."""

    _provider_configuration._dotenv_loaded = True
    env = {
        "LANGCHAIN_PROVIDER": "deepseek",
        "LANGCHAIN_MODEL_NAME": "deepseek-v4-pro",
        "DEEPSEEK_API_KEY": "sk-super-secret",
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1?token=secret",
        "HTTPS_PROXY": "http://user:pass@proxy.local:8888",
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "TIMEOUT_SECONDS": "7",
        "MAX_RETRIES": "5",
    }

    with patch.dict(os.environ, env, clear=True):
        diagnostics = provider_diagnostics(policy=ToolPolicy.from_config(get_env_config()))

    encoded = json.dumps(diagnostics, sort_keys=True)
    assert diagnostics["provider"] == "deepseek"
    assert diagnostics["model"] == "deepseek-v4-pro"
    assert diagnostics["base_url"] == "https://api.deepseek.com"
    assert diagnostics["timeout_seconds"] == 7
    assert diagnostics["max_retries"] == 5
    assert diagnostics["api_key"]["DEEPSEEK_API_KEY"] == "set"
    assert diagnostics["proxy"]["HTTPS_PROXY"] == "http://proxy.local:8888"
    assert diagnostics["proxy"]["NO_PROXY"] == "set"
    assert "langchain-openai" in diagnostics["packages"]
    assert "sk-super-secret" not in encoded
    assert "user:pass" not in encoded
    assert "token=secret" not in encoded


def test_provider_capabilities_are_provider_specific() -> None:
    """DeepSeek, Kimi, Gemini, and OpenRouter should not share one mutation bag."""
    deepseek = get_provider_capabilities("deepseek", "deepseek-v4-pro")
    kimi = get_provider_capabilities("moonshot", "kimi-k2.6")
    gemini = get_provider_capabilities("gemini", "gemini-3.5-flash")
    openrouter = get_provider_capabilities("openrouter", "deepseek/deepseek-v4-pro")

    assert deepseek.capture_reasoning is True
    assert deepseek.send_reasoning_content is False
    assert deepseek.gemini_thought_signatures is False

    assert kimi.capture_reasoning is True
    assert kimi.send_reasoning_content is True
    assert kimi.default_headers["User-Agent"].startswith("Vibe-Trading/")

    assert gemini.gemini_thought_signatures is True
    assert gemini.send_reasoning_content is False

    assert openrouter.openrouter_reasoning_body is True
    assert openrouter.send_reasoning_content is False


def test_retired_presets_are_absent_from_provider_lookup() -> None:
    retired = {"novita", "spark", "iflytek"}
    assert provider_names().isdisjoint(retired)
    for name in retired:
        assert get_provider_capabilities(name).name == "openai"


def test_reasoning_effort_extra_body_is_openrouter_only() -> None:
    """LANGCHAIN_REASONING_EFFORT should not leak into official DeepSeek payloads."""

    _provider_configuration._dotenv_loaded = True
    captured: dict = {}

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    env = {
        "LANGCHAIN_PROVIDER": "deepseek",
        "DEEPSEEK_API_KEY": "ds-test",
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1",
        "LANGCHAIN_MODEL_NAME": "deepseek-v4-pro",
        "LANGCHAIN_REASONING_EFFORT": "high",
        "VIBE_TRADING_DEEPSEEK_ADAPTER": "openai-compatible",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch.object(openai_adapter, "ChatOpenAIWithReasoning", _FakeChatOpenAI):
            build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert captured["extra_body"] is None


def test_kimi_user_agent_header_is_moonshot_only() -> None:
    """Kimi whitelist headers should be scoped to Moonshot/Kimi."""

    _provider_configuration._dotenv_loaded = True
    captured: dict = {}

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    env = {
        "LANGCHAIN_PROVIDER": "moonshot",
        "MOONSHOT_API_KEY": "mk-test",
        "MOONSHOT_BASE_URL": "https://api.moonshot.ai/v1",
        "LANGCHAIN_MODEL_NAME": "kimi-k2.6",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch.object(openai_adapter, "ChatOpenAIWithReasoning", _FakeChatOpenAI):
            build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert captured["default_headers"]["User-Agent"].startswith("Vibe-Trading/")

    captured.clear()
    env = {
        "LANGCHAIN_PROVIDER": "openai",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_BASE_URL": "https://api.openai.com/v1",
        "LANGCHAIN_MODEL_NAME": "gpt-4",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch.object(openai_adapter, "ChatOpenAIWithReasoning", _FakeChatOpenAI):
            build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert "default_headers" not in captured


def test_kimi_user_agent_respects_moonshot_user_agent_env_var() -> None:
    """MOONSHOT_USER_AGENT should override the default User-Agent header."""

    _provider_configuration._dotenv_loaded = True
    captured: dict = {}

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    env = {
        "LANGCHAIN_PROVIDER": "moonshot",
        "MOONSHOT_API_KEY": "mk-test",
        "MOONSHOT_BASE_URL": "https://api.moonshot.ai/v1",
        "LANGCHAIN_MODEL_NAME": "kimi-k2.6",
        "MOONSHOT_USER_AGENT": "MyCustomAgent/2.0",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch.object(openai_adapter, "ChatOpenAIWithReasoning", _FakeChatOpenAI):
            build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert captured["default_headers"]["User-Agent"] == "MyCustomAgent/2.0"

    captured.clear()
    del env["MOONSHOT_USER_AGENT"]
    with patch.dict(os.environ, env, clear=True):
        with patch.object(openai_adapter, "ChatOpenAIWithReasoning", _FakeChatOpenAI):
            build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert captured["default_headers"]["User-Agent"].startswith("Vibe-Trading/")


def test_kimi_inference_respects_custom_user_agent() -> None:
    """Model name inference to moonshot should still use the override User-Agent."""
    moonshot = get_provider_capabilities(None, "kimi-k2.6")
    assert moonshot.name == "moonshot"
    assert "User-Agent" in moonshot.default_headers


def test_nvidia_provider_uses_bearer_auth_with_compatibility_user_agent() -> None:
    """NVIDIA needs a provider UA preset, not a duplicate secret header."""
    nvidia = get_provider_capabilities("nvidia-nim", "nvidia/nemotron")

    assert nvidia.name == "nvidia"
    assert nvidia.api_key_env == "NVIDIA_API_KEY"
    assert nvidia.base_url_env == "NVIDIA_BASE_URL"
    assert nvidia.default_headers["User-Agent"].startswith("Vibe-Trading/")
    assert "X-NVIDIA-API-Key" not in nvidia.default_headers


def test_nvidia_build_passes_only_capability_headers() -> None:
    """NVIDIA's preset must reach ChatOpenAI without secret duplication."""

    captured: dict = {}

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    env = {
        "LANGCHAIN_PROVIDER": "nvidia",
        "NVIDIA_API_KEY": "nvapi-test",
        "NVIDIA_BASE_URL": "https://integrate.api.nvidia.com/v1",
        "LANGCHAIN_MODEL_NAME": "nvidia/nemotron-3-ultra-550b-a55b",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch.object(openai_adapter, "ChatOpenAIWithReasoning", _FakeChatOpenAI):
            _provider_configuration._dotenv_loaded = True
            build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert captured["vibe_provider"] == "nvidia"
    assert captured["default_headers"]["User-Agent"].startswith("Vibe-Trading/")
    assert "X-NVIDIA-API-Key" not in captured["default_headers"]


def test_deepseek_native_adapter_is_used_when_available(monkeypatch) -> None:
    """DeepSeek should prefer the optional native adapter when installed."""
    import sys
    from types import SimpleNamespace


    _provider_configuration._dotenv_loaded = True
    captured: dict = {}

    class _FakeChatDeepSeek:
        root_client = root_async_client = None

        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setitem(sys.modules, "langchain_deepseek", SimpleNamespace(ChatDeepSeek=_FakeChatDeepSeek))
    env = {
        "LANGCHAIN_PROVIDER": "deepseek",
        "DEEPSEEK_API_KEY": "ds-test",
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1",
        "LANGCHAIN_MODEL_NAME": "deepseek-v4-pro",
    }

    with patch.dict(os.environ, env, clear=True):
        llm = build_llm(policy=ToolPolicy.from_config(get_env_config()))

    assert isinstance(llm, _FakeChatDeepSeek)
    assert captured["model"] == "deepseek-v4-pro"
    assert captured["api_key"] == "ds-test"
    assert captured["base_url"] == "https://api.deepseek.com/v1"


@pytest.mark.parametrize("name", ["novita", "spark", "iflytek", "Spark"])
def test_a_removed_provider_is_refused_instead_of_falling_back_to_openai(name: str) -> None:
    env = {
        "LANGCHAIN_PROVIDER": name,
        "LANGCHAIN_MODEL_NAME": "spark-max",
        "OPENAI_API_KEY": "sk-openai-test",
        "OPENAI_BASE_URL": "https://example.invalid/v1",
    }
    with pytest.raises(ValueError, match=r"removed in Vibe-Trading 0\.1\.20"):
        get_llm_credentials(name, "spark-max", environment=env)
    with pytest.raises(ValueError, match="LANGCHAIN_PROVIDER=openai"):
        resolve_config(environment=env)


def test_an_unknown_provider_that_was_never_catalogued_keeps_its_fallback() -> None:
    env = {"OPENAI_API_KEY": "sk-openai-test", "OPENAI_BASE_URL": "https://example.invalid/v1"}
    creds = get_llm_credentials("not-a-catalogued-name", "m", environment=env)
    assert creds["base_url"] == "https://example.invalid/v1"


@pytest.mark.parametrize("provider", ["spark", "custom"])
def test_preflight_reports_a_refused_provider_without_crashing_startup(monkeypatch, tmp_path, provider):
    import src.preflight as preflight

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("LANGCHAIN_PROVIDER", provider)
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "m1")
    monkeypatch.setattr("src.providers.settings._ensure_dotenv", lambda: None)
    monkeypatch.setattr("src.providers.settings._sync_provider_env", lambda: None)

    result = preflight._check_llm_provider()

    assert result.status == "error"
    assert result.critical is True


@pytest.mark.parametrize(("environment", "source"), [
    (dict(LANGCHAIN_PROVIDER="openai", LANGCHAIN_MODEL_NAME="deepseek-v4-pro",
          OPENAI_API_KEY="test-gateway", OPENAI_BASE_URL="https://gateway.invalid/v1",
          DEEPSEEK_API_KEY="test-other"), "OPENAI_API_KEY"),
    (dict(LANGCHAIN_PROVIDER="anthropic", LANGCHAIN_MODEL_NAME="claude-x",
          ANTHROPIC_AUTH_TOKEN="test-bearer"), "ANTHROPIC_AUTH_TOKEN"),
    (dict(LANGCHAIN_PROVIDER="deepseek", LANGCHAIN_MODEL_NAME="deepseek-v4-pro",
          OPENAI_API_KEY="test-legacy"), "OPENAI_API_KEY"),
])
def test_doctor_reports_actual_credential_source_without_exposing_value(monkeypatch, environment, source):
    from src.providers import diagnostics

    snapshot = resolve_config(environment=environment)
    monkeypatch.setattr(diagnostics, "resolve_config", lambda: snapshot)
    report = provider_diagnostics(policy=ToolPolicy.from_config(get_env_config()))
    auth = report["http_header_env"]["authorization"]
    assert auth["source"] == source and auth["set"] and auth["length"] == len(environment[source])
    assert environment[source] not in json.dumps(report)
