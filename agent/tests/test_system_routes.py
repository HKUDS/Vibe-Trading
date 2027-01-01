"""Route-level contracts for the system endpoints.

Exercises the REST surface mounted by ``register_system_routes``:
``/live`` + ``/ready`` (VT-008 liveness/readiness split) and the hardened
``/correlation`` endpoint (VT-005: auth + per-IP rate limit + masked errors).

Each test drives the app through ``TestClient``. The default ``TestClient``
client host (``testclient``) and explicit ``127.0.0.1`` are treated as loopback
callers, so ``require_auth`` passes without a configured API key; a non-loopback
client with a configured key is used to prove the auth gate rejects.
"""

from __future__ import annotations

import asyncio
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

import api_server
from src.api import system_routes
from src.config.accessor import reset_env_config

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def local_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Loopback client with no API key configured (dev-mode: auth passes)."""
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


@pytest.fixture(autouse=True)
def _reset_correlation_limiter() -> None:
    """Clear the module-level rate limiter so tests never leak hits into each other."""
    system_routes._correlation_rate_limiter.reset()


# ---------------------------------------------------------------------------
# VT-008 — /live, /health alias, /ready
# ---------------------------------------------------------------------------


def test_live_returns_healthy(local_client: TestClient):
    resp = local_client.get("/live")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["service"] == "Vibe-Trading API"


def test_health_alias_is_removed(local_client: TestClient):
    resp = local_client.get("/health")
    assert resp.status_code == 404


def test_ready_returns_200_when_provider_ready(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(system_routes, "_provider_readiness", lambda: (True, "ready"))
    resp = local_client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["service"] == "Vibe-Trading API"


def test_ready_returns_503_when_provider_not_ready(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        system_routes,
        "_provider_readiness",
        lambda: (False, "LLM provider not configured"),
    )
    resp = local_client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["detail"] == "LLM provider not configured"


def test_readiness_helper_real_missing_credential(monkeypatch: pytest.MonkeyPatch):
    """The un-mocked helper flags a configured provider with no credential."""
    from src.providers import settings

    # Neutralize the .env reload inside _sync_provider_env so the test fully
    # controls the environment (otherwise a machine-local OPENAI_API_KEY leaks in).
    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "gpt-4o-mini")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    reset_env_config()

    ready, reason = system_routes._provider_readiness()
    assert ready is False
    assert "credential" in reason.lower()


def test_readiness_helper_real_ready(monkeypatch: pytest.MonkeyPatch):
    """The un-mocked helper reports ready when provider+model+key are present."""

    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "gpt-4o-mini")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key")
    reset_env_config()

    ready, reason = system_routes._provider_readiness()
    assert ready is True
    assert reason == "ready"


def test_readiness_helper_missing_provider(monkeypatch: pytest.MonkeyPatch):

    monkeypatch.setenv("LANGCHAIN_PROVIDER", "")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "")
    reset_env_config()

    ready, reason = system_routes._provider_readiness()
    assert ready is False
    assert "provider" in reason.lower()


# ---------------------------------------------------------------------------
# VT-005 — /correlation auth + rate limit + error masking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("endpoint", ["/correlation/analysis", "/api/system/update"])
def test_system_routes_require_auth_for_remote_client(monkeypatch: pytest.MonkeyPatch, endpoint):
    """A non-loopback caller with a configured key but no token is rejected."""
    monkeypatch.setenv("API_AUTH_KEY", "server-secret")
    reset_env_config()
    remote = TestClient(api_server.app, client=("203.0.113.9", 51000))
    resp = remote.get(endpoint, params={"codes": "AAPL,SPY"})
    assert resp.status_code == 401


def test_correlation_allows_local_and_masks_generic_error(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """A generic backend failure must not leak its exception text to the client."""
    import backtest.correlation as corr

    def _boom(**_kwargs):
        raise RuntimeError("sensitive internal detail: db=prod host=10.0.0.5")

    monkeypatch.setattr(corr, "compute_correlation_analysis", _boom)
    resp = local_client.get("/correlation/analysis", params={"codes": "AAPL,SPY"})
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert detail == "Data request failed. Check data-source connectivity and retry."
    assert "sensitive internal detail" not in detail


def test_correlation_value_error_still_surfaces_message(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Hand-raised validation errors remain user-facing (unchanged behavior)."""
    import backtest.correlation as corr

    def _bad(**_kwargs):
        raise ValueError("Not enough overlapping history")

    monkeypatch.setattr(corr, "compute_correlation_analysis", _bad)
    resp = local_client.get("/correlation/analysis", params={"codes": "AAPL,SPY"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Not enough overlapping history"


def test_correlation_rate_limit_returns_429(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Exceeding the per-client window yields 429 with a generic message."""
    import backtest.correlation as corr

    monkeypatch.setattr(
        corr,
        "compute_correlation_analysis",
        lambda **_kwargs: {"labels": ["AAPL", "SPY"], "matrix": [[1.0, 0.5], [0.5, 1.0]]},
    )
    # Tighten the limiter to make the boundary cheap and deterministic.
    monkeypatch.setattr(
        system_routes,
        "_correlation_rate_limiter",
        system_routes._SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0),
    )

    ok1 = local_client.get("/correlation/analysis", params={"codes": "AAPL,SPY"})
    ok2 = local_client.get("/correlation/analysis", params={"codes": "AAPL,SPY"})
    blocked = local_client.get("/correlation/analysis", params={"codes": "AAPL,SPY"})

    assert ok1.status_code == 200
    assert ok2.status_code == 200
    assert blocked.status_code == 429
    assert blocked.json()["detail"] == "Rate limit exceeded, try again later"


def test_correlation_rate_limiter_is_per_client(monkeypatch: pytest.MonkeyPatch):
    """Distinct client IPs get independent budgets."""
    limiter = system_routes._SlidingWindowRateLimiter(max_requests=1, window_seconds=60.0)
    assert limiter.allow("1.1.1.1") is True
    assert limiter.allow("1.1.1.1") is False
    assert limiter.allow("2.2.2.2") is True


@pytest.mark.parametrize(
    ("path", "module_name", "function_name"),
    [
        ("/correlation/analysis", "backtest.correlation", "compute_correlation_analysis"),
    ],
)
def test_slow_analysis_does_not_block_other_api_requests(
    monkeypatch: pytest.MonkeyPatch, path: str, module_name: str, function_name: str
):
    """Health must respond while a price-data computation is still waiting."""
    import importlib

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def compute(**kwargs):
        started.set()
        release.wait(timeout=1)
        finished.set()
        return {"labels": kwargs["codes"], "matrix": [[1.0, 0.5], [0.5, 1.0]]}

    monkeypatch.setattr(importlib.import_module(module_name), function_name, compute)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    transport = httpx.ASGITransport(app=api_server.app, client=("127.0.0.1", 50000))
    async def probe():
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            analysis = asyncio.create_task(client.get(path, params={"codes": "AAPL,SPY"}))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                health = await client.get("/live")
                assert health.status_code == 200
                assert not finished.is_set(), "Analysis blocked the API event loop"
            finally:
                release.set()
                response = await analysis
            assert response.status_code == 200
            assert response.json()["labels"] == ["AAPL", "SPY"]

    asyncio.run(probe())


@pytest.mark.parametrize("latest,available", [("99.0.0", True), ("0.0.1", False)])
def test_update_check_preserves_install_kind(local_client, monkeypatch, latest, available):
    from src import update

    monkeypatch.setattr(update, "fetch_latest_version", lambda: latest)
    monkeypatch.setattr(update, "detect_install_kind", lambda: "editable")
    response = local_client.get("/api/system/update")
    assert response.status_code == 200
    assert response.json() == {
        "current_version": api_server.APP_VERSION,
        "latest_version": latest, "available": available,
        "method": "container" if any(update.Path(p).exists() for p in ("/.dockerenv", "/run/.containerenv")) else "editable",
    }


def test_update_check_failure_is_not_up_to_date(local_client, monkeypatch):
    from src import update

    def unavailable():
        raise ValueError("private upstream detail")

    monkeypatch.setattr(update, "fetch_latest_version", unavailable)
    response = local_client.get("/api/system/update")
    assert response.status_code == 503
    assert "private" not in response.text


@pytest.mark.parametrize("payload", [None, [], {"info": None}, {"info": {"version": 99}}])
def test_update_rejects_malformed_upstream_payload(local_client, monkeypatch, payload):
    from src import update

    response = httpx.Response(200, json=payload, request=httpx.Request("GET", update.PYPI_JSON_URL))
    monkeypatch.setattr(update.requests, "get", lambda *a, **k: response)
    result = local_client.get("/api/system/update")
    assert result.status_code == 503
    assert result.json() == {"detail": "Could not check for updates. Try again later."}


def test_readiness_reports_environment_override_and_applied_save(local_client, monkeypatch, tmp_path):
    """Readiness follows the process now and the saved provider on the next request."""
    from src.config.accessor import reset_env_config
    from src.providers import settings

    path = tmp_path / ".env"
    path.write_text("LANGCHAIN_PROVIDER=openrouter\nLANGCHAIN_MODEL_NAME=deepseek/deepseek-v3.2\n")
    monkeypatch.setattr(api_server, "ENV_PATH", path)
    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "moonshot")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "kimi-k2.6")
    for key in ("MOONSHOT_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL",
                "LANGCHAIN_TEMPERATURE", "MAX_RETRIES", "TIMEOUT_SECONDS"):
        monkeypatch.setenv(key, "")
    try:
        path_readiness = "/api/system/llm-readiness"
        runtime = local_client.get(path_readiness).json()
        assert (runtime["provider"], runtime["model"]) == ("moonshot", "kimi-k2.6")
        assert (runtime["ready"], runtime["source"], runtime["reason"]) == (
            False, "process_environment", "missing_key",
        )
        assert runtime["failure"]["kind"] == "llm_not_configured"
        explicit = local_client.get(path_readiness, params={"provider": "moonshot", "model": ""}).json()
        assert (explicit["source"], explicit["reason"]) == ("session", "missing_model")

        saved = local_client.get("/settings/llm").json()
        assert (saved["provider"], saved["model_name"]) == ("moonshot", "kimi-k2.6")
        update = local_client.put("/settings/llm", json={
            "provider": "openrouter", "model_name": "deepseek/deepseek-v3.2", "api_key": "fixture-key",
        })
        assert update.status_code == 200
        applied = local_client.get(path_readiness)
        assert applied.json() == {
            "provider": "openrouter", "model": "deepseek/deepseek-v3.2", "source": "saved_settings",
            "ready": True, "reason": None, "failure": None,
        }
        assert "fixture-key" not in applied.text
    finally:
        reset_env_config()


def test_host_alias_is_resolved_at_call_time(monkeypatch):
    import sys
    from types import SimpleNamespace
    from src.api import _compat

    observed = []
    alias = SimpleNamespace(_validate_path_param=lambda *args: observed.append(args))
    monkeypatch.setitem(sys.modules, "agent.api_server", alias)
    assert _compat._api_host() is api_server
    monkeypatch.delitem(sys.modules, "api_server")
    _compat._host_validate_path_param("run_1", "run")
    assert observed == [("run_1", "run")]
    _compat.set_host_attr("setting", 3)
    assert _compat.host_attr("setting", None) == alias.setting == 3


def test_readiness_uses_only_the_selected_connection(local_client, monkeypatch):
    from src.providers import settings

    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "deepseek")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "deepseek-v4-pro")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-unrelated")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://relay.invalid/v1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    missing = local_client.get("/ready")
    assert missing.status_code == 503 and "credential" in missing.json()["detail"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-dedicated")
    assert local_client.get("/ready").status_code == 200
