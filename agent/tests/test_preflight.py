"""Tests for startup preflight checks."""

from __future__ import annotations

import sys

import requests

from src import preflight


def _configure_llm_preflight(monkeypatch) -> None:
    """Install a minimal OpenAI-compatible provider environment for preflight tests."""
    from src.providers import settings
    from src.providers import diagnostics

    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "gpt-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1")
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setattr(settings, "_sync_provider_env", lambda: None)
    monkeypatch.setattr(
        diagnostics,
        "provider_diagnostics",
        lambda *, policy: {
            "base_url": "https://example.test/v1",
            "timeout_seconds": 120,
            "max_retries": 2,
            "proxy": {},
        },
    )


def test_llm_preflight_probe_does_not_follow_redirects(monkeypatch) -> None:
    """A redirect response still proves the HTTPS provider base is reachable."""
    _configure_llm_preflight(monkeypatch)
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, **kwargs: object) -> object:
        calls.append((url, kwargs))
        response = requests.Response()
        response.status_code = 307
        return response

    monkeypatch.setattr(requests, "get", fake_get)

    result = preflight._check_llm_provider()

    assert result.status == "ready"
    assert calls == [
        (
            "https://example.test",
            {
                "timeout": 10,
                "allow_redirects": False,
            },
        )
    ]


def test_llm_preflight_probe_reports_request_errors(monkeypatch) -> None:
    """Request failures remain critical errors for the LLM provider check."""
    _configure_llm_preflight(monkeypatch)

    def fake_get(url: str, **kwargs: object) -> object:
        del url, kwargs
        raise requests.Timeout("timed out")

    monkeypatch.setattr(requests, "get", fake_get)

    result = preflight._check_llm_provider()

    assert result.status == "error"
    assert result.critical is True
    assert "Timeout: timed out" in result.message


def test_copilot_preflight_uses_sdk_auth_instead_of_openai_base_url(
    monkeypatch,
) -> None:
    """Copilot has no OpenAI base URL because the official SDK owns transport."""
    import src.providers.copilot_auth as copilot_auth
    from src.providers import settings
    from src.providers import diagnostics

    monkeypatch.setenv("LANGCHAIN_PROVIDER", "copilot")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "claude-sonnet-5")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setattr(settings, "_sync_provider_env", lambda: None)
    monkeypatch.setattr(
        diagnostics,
        "provider_diagnostics",
        lambda *, policy: {
            "base_url": "https://api.githubcopilot.com",
            "timeout_seconds": 120,
            "max_retries": 2,
            "proxy": {},
        },
    )
    monkeypatch.setattr(
        copilot_auth,
        "get_copilot_auth_status",
        lambda: (True, "sykuang (via gh)"),
        raising=False,
    )

    result = preflight._check_llm_provider()

    assert result.status == "ready"
    assert result.critical is False
    assert "sykuang (via gh)" in result.message


def test_akshare_check_uses_spec_without_import(monkeypatch) -> None:
    """AKShare's package import is heavy; preflight should only check discovery."""
    monkeypatch.delitem(sys.modules, "akshare", raising=False)
    monkeypatch.setattr(preflight, "find_spec", lambda name: object() if name == "akshare" else None)

    result = preflight._check_akshare()

    assert result.status == "ready"
    assert result.message == "installed"
    assert "akshare" not in sys.modules


def test_akshare_check_skips_when_missing(monkeypatch) -> None:
    monkeypatch.setattr(preflight, "find_spec", lambda name: None)

    result = preflight._check_akshare()

    assert result.status == "skipped"
    assert result.message == "package not installed"


def test_content_filter_threshold_check(monkeypatch) -> None:
    """Content Filter Threshold row must appear in preflight output."""
    monkeypatch.setenv("CONTENT_FILTER_WARNING_THRESHOLD", "0.10")

    result = preflight._check_content_filter_threshold()

    assert result.name == "Content Filter Threshold"
    assert result.status == "ready"
    assert "10%" in result.message
    assert "CONTENT_FILTER_WARNING_THRESHOLD" in result.message


def test_content_filter_threshold_default(monkeypatch) -> None:
    """Default threshold is 5% when env var is unset."""
    monkeypatch.delenv("CONTENT_FILTER_WARNING_THRESHOLD", raising=False)

    result = preflight._check_content_filter_threshold()

    assert result.name == "Content Filter Threshold"
    assert result.status == "ready"
    assert "5%" in result.message


def test_preflight_contacts_no_data_source(monkeypatch) -> None:
    """Only the LLM provider is contacted at startup (#2178)."""
    import src.data_gateway.reads as reads
    import src.data_gateway.skill_sources as skill_sources

    def refuse(*_args, **_kwargs):
        raise AssertionError("preflight contacted a data source")

    monkeypatch.setattr(reads, "public_http_get", refuse)
    monkeypatch.setattr(skill_sources, "yahoo_ticker", refuse)
    monkeypatch.setattr(
        preflight,
        "_check_llm_provider",
        lambda: preflight.CheckResult(name="LLM", status="ready", message="", impact=""),
    )

    names = [result.name for result in preflight.run_preflight()]

    assert "OKX API" not in names and "yfinance" not in names
    assert names[0] == "LLM"


def test_ccxt_preflight_checks_installation_only(monkeypatch) -> None:
    """Leave exchange imports to the loader while reporting missing packages."""
    monkeypatch.setattr(preflight, "find_spec", lambda name: object() if name == "ccxt" else None)
    assert preflight._check_ccxt().status == "ready"
    monkeypatch.setattr(preflight, "find_spec", lambda name: None)
    assert preflight._check_ccxt().status == "skipped"


def test_desktop_checks_configuration_offline(monkeypatch):
    _configure_llm_preflight(monkeypatch)
    monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
    assert preflight._check_llm_provider().status == "skipped"
    monkeypatch.setenv("TUSHARE_TOKEN", "fixture")
    preflight.reset_env_config()
    monkeypatch.setattr(preflight, "find_spec", lambda name: None)
    assert preflight._check_tushare().status == "skipped"
    monkeypatch.setattr(preflight, "find_spec", lambda name: object())
    assert preflight._check_tushare().status == "ready"
    preflight.reset_env_config()
