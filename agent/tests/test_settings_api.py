"""Regression tests for local settings API endpoints."""

from __future__ import annotations
from src.providers import settings as provider_settings

import json
import os
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api_server
from src.api import settings_routes
from tests.module_os_helpers import patch_module_os


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    env_example = tmp_path / ".env.example"
    env_path = tmp_path / ".env"
    env_example.write_text(
        "\n".join(
            [
                "LANGCHAIN_PROVIDER=openrouter",
                "LANGCHAIN_MODEL_NAME=deepseek/deepseek-v4-pro",
                "OPENROUTER_BASE_URL=https://openrouter.ai/api/v1",
                "OPENROUTER_API_KEY=sk-or-v1-your-key-here",
                "LANGCHAIN_TEMPERATURE=0.2",
                "TIMEOUT_SECONDS=90",
                "MAX_RETRIES=3",
                "LANGCHAIN_REASONING_EFFORT=max",
                "TUSHARE_TOKEN=your-tushare-token",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(api_server, "ENV_PATH", env_path)
    monkeypatch.setattr(api_server, "LEGACY_ENV_PATH", tmp_path / "legacy" / ".env", raising=False)
    monkeypatch.setattr(api_server, "ENV_EXAMPLE_PATH", env_example)
    monkeypatch.setattr(api_server, "_baostock_supported", lambda: False)
    monkeypatch.setattr(api_server, "_baostock_installed", lambda: False)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


@contextmanager
def _model_list_server(payload, received):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            received.append((self.path, self.headers.get("Authorization")))
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_get_llm_settings_is_side_effect_free_and_hides_placeholders(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.get("/settings/llm")

    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "openrouter"
    assert body["model_name"] == "deepseek/deepseek-v4-pro"
    assert body["api_key_configured"] is False
    assert body["api_key_hint"] is None
    assert not Path(body["env_path"]).is_absolute()
    assert body["env_path"].endswith(".env")
    assert body["reasoning_effort"] == "max"
    advertised_providers = {provider["name"] for provider in body["providers"]}
    assert advertised_providers.isdisjoint({"novita", "spark", "iflytek"})
    assert not (tmp_path / ".env").exists()


def test_extract_model_ids_normalizes_openai_compatible_payloads() -> None:
    assert settings_routes._extract_model_ids(
        {"data": [{"id": "model-b"}, {"id": "model-a"}, {"id": "model-a"}]}
    ) == ["model-a", "model-b"]
    assert settings_routes._extract_model_ids(
        {"models": [{"name": "models/gemini-test"}, "custom-model"]}
    ) == ["custom-model", "models/gemini-test"]


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        (
            {"provider": "openrouter", "base_url": "https://openrouter.ai/api/v1"},
            "api_key_required",
        ),
        # gh_cli used to build "gh_cli_discovery_unsupported", which the response
        # model rejects; it shares the OAuth code instead.
        ({"provider": "copilot"}, "oauth_discovery_unsupported"),
    ],
)
def test_model_discovery_returns_stable_warning_codes_not_english_prose(
    client: TestClient,
    payload: dict[str, str],
    expected_code: str,
) -> None:
    response = client.post("/settings/llm/models", json=payload)

    assert response.status_code == 200
    assert response.json()["warning_code"] == expected_code
    assert "warning" not in response.json()


def test_list_llm_models_uses_unsaved_form_values(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, str] = {}

    async def fake_list(provider, *, base_url: str, api_key: str, disable_proxy: bool):
        del disable_proxy
        observed.update(provider=provider.name, base_url=base_url, api_key=api_key)
        return settings_routes.LLMModelsResponse(
            provider=provider.name,
            models=[provider.default_model, "deepseek-v4-flash"],
            source="provider",
        )

    monkeypatch.setattr(settings_routes, "_list_provider_models", fake_list)
    response = client.post(
        "/settings/llm/models",
        json={
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "temporary-form-key",
        },
    )

    assert response.status_code == 200
    assert response.json()["models"] == ["deepseek-v4-pro", "deepseek-v4-flash"]
    assert observed == {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "temporary-form-key",
    }


def test_list_llm_models_does_not_send_saved_key_to_unsaved_endpoint(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "LANGCHAIN_PROVIDER=deepseek",
                "LANGCHAIN_MODEL_NAME=deepseek-v4-pro",
                "DEEPSEEK_BASE_URL=https://api.deepseek.com/v1",
                "DEEPSEEK_API_KEY=stored-secret-key",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    observed: list[tuple[str, str]] = []

    async def fake_list(provider, *, base_url: str, api_key: str, disable_proxy: bool):
        del provider, disable_proxy
        observed.append((base_url, api_key))
        return settings_routes.LLMModelsResponse(
            provider="deepseek",
            models=["deepseek-v4-pro"],
            source="provider",
        )

    monkeypatch.setattr(settings_routes, "_list_provider_models", fake_list)

    trusted = client.post(
        "/settings/llm/models",
        json={"provider": "deepseek", "base_url": "https://api.deepseek.com/v1"},
    )
    untrusted = client.post(
        "/settings/llm/models",
        json={"provider": "deepseek", "base_url": "https://models.example.test/v1"},
    )

    assert trusted.status_code == 200
    assert untrusted.status_code == 200
    assert observed == [
        ("https://api.deepseek.com/v1", "stored-secret-key"),
        ("https://models.example.test/v1", ""),
    ]


@pytest.mark.parametrize("exported", [False, True])
@pytest.mark.parametrize(("disable_proxy", "expected_direct"), [("1", True), ("0", False)])
def test_model_discovery_direct_option_bypasses_environment_proxy(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    disable_proxy: str, expected_direct: bool, exported: bool,
) -> None:
    if exported:
        monkeypatch.setenv("VIBE_TRADING_DISABLE_HTTP_PROXY", disable_proxy)
        (tmp_path / ".env").write_text("")
    else:
        monkeypatch.delenv("VIBE_TRADING_DISABLE_HTTP_PROXY", raising=False)
        (tmp_path / ".env").write_text(f"VIBE_TRADING_DISABLE_HTTP_PROXY={disable_proxy}\n")
    provider_received = []
    proxy_received = []
    with _model_list_server({"data": [{"id": "direct-model"}]}, provider_received) as provider_url:
        with _model_list_server({"data": [{"id": "proxied-model"}]}, proxy_received) as proxy_url:
            for name in ("HTTP_PROXY", "http_proxy"):
                monkeypatch.setenv(name, proxy_url)
            for name in ("NO_PROXY", "no_proxy"):
                monkeypatch.delenv(name, raising=False)

            response = client.post(
                "/settings/llm/models",
                json={
                    "provider": "openrouter",
                    "base_url": provider_url,
                    "api_key": "private-fixture-key",
                },
            )

    assert response.status_code == 200
    if expected_direct:
        assert proxy_received == []
        assert provider_received == [("/models", "Bearer private-fixture-key")]
        expected_model, unexpected_model = "direct-model", "proxied-model"
    else:
        assert provider_received == []
        assert len(proxy_received) == 1
        assert proxy_received[0][0].endswith("/models")
        assert proxy_received[0][1] == "Bearer private-fixture-key"
        expected_model, unexpected_model = "proxied-model", "direct-model"
    assert expected_model in response.json()["models"]
    assert unexpected_model not in response.json()["models"]


@pytest.mark.parametrize("placeholder", ["sk-xxx", "xxx", "gsk_xxx", "sk-ant-xxx", "nvapi-xxx", "sk-kimi-xxx"])
def test_llm_settings_treat_documented_key_placeholders_as_unconfigured(
    client: TestClient, tmp_path: Path, placeholder: str,
) -> None:
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "LANGCHAIN_PROVIDER=deepseek",
                "LANGCHAIN_MODEL_NAME=deepseek-v4-pro",
                f"DEEPSEEK_API_KEY={placeholder}",
                "DEEPSEEK_BASE_URL=https://api.deepseek.com/v1",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    response = client.get("/settings/llm")

    assert response.status_code == 200
    body = response.json()
    assert body["api_key_configured"] is False
    assert body["api_key_hint"] is None
    assert placeholder not in response.text


def test_update_llm_settings_persists_project_env(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.put(
        "/settings/llm",
        json={
            "provider": "openrouter",
            "model_name": "deepseek/deepseek-v4-pro",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": "or-secret-value",
            "temperature": 0.1,
            "timeout_seconds": 45,
            "max_retries": 1,
            "reasoning_effort": "max",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "openrouter"
    assert body["api_key_configured"] is True
    assert body["api_key_hint"] is None
    assert "or-secret-value" not in response.text
    assert "or-s...alue" not in response.text

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "LANGCHAIN_PROVIDER=openrouter" in env_text
    assert "OPENROUTER_API_KEY=or-secret-value" in env_text
    assert "LANGCHAIN_REASONING_EFFORT=max" in env_text
    assert "sk-or-v1-your-key-here" not in env_text


def test_update_deepseek_settings_uses_exact_reported_payload(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.put(
        "/settings/llm",
        json={
            "provider": "deepseek",
            "model_name": "deepseek-v4-pro",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-deepseek-test",
            "temperature": 0.0,
            "timeout_seconds": 120,
            "max_retries": 2,
            "reasoning_effort": "",
        },
    )

    assert response.status_code == 200
    assert response.json()["provider"] == "deepseek"
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "DEEPSEEK_API_KEY=sk-deepseek-test" in env_text
    assert "DEEPSEEK_BASE_URL=https://api.deepseek.com/v1" in env_text


@pytest.mark.parametrize("provider,key", [
    ("deepseek", "DEEPSEEK_API_KEY"), ("opencode", "OPENCODE_API_KEY"),
])
def test_desktop_secure_mode_never_persists_injected_llm_key(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    key: str,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    monkeypatch.setenv(key, "dpapi-decrypted-key")

    response = client.put(
        "/settings/llm",
        json={
            "provider": provider,
            "model_name": "test-model",
        },
    )

    assert response.status_code == 200
    assert response.json()["api_key_configured"] is True
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "dpapi-decrypted-key" not in env_text
    assert f"{key}=" in env_text


@pytest.mark.parametrize(
    ("provider", "api_key_env", "base_url_env", "base_url"),
    [
        (
            "siliconflow-cn",
            "SILICONFLOW_API_KEY",
            "SILICONFLOW_BASE_URL",
            "https://api.siliconflow.cn/v1",
        ),
        (
            "siliconflow-global",
            "SILICONFLOW_GLOBAL_API_KEY",
            "SILICONFLOW_GLOBAL_BASE_URL",
            "https://api.siliconflow.com/v1",
        ),
    ],
)
def test_update_siliconflow_settings_uses_provider_namespace(
    client: TestClient,
    tmp_path: Path,
    provider: str,
    api_key_env: str,
    base_url_env: str,
    base_url: str,
) -> None:
    response = client.put(
        "/settings/llm",
        json={
            "provider": provider,
            "model_name": "deepseek-ai/DeepSeek-V3.1-Terminus",
            "base_url": base_url,
            "api_key": "sk-siliconflow-test",
        },
    )

    assert response.status_code == 200
    assert response.json()["provider"] == provider
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert f"{api_key_env}=sk-siliconflow-test" in env_text
    assert f"{base_url_env}={base_url}" in env_text


def test_settings_write_migrates_legacy_env_to_canonical_path(
    client: TestClient, tmp_path: Path,
) -> None:
    legacy_path = tmp_path / "legacy" / ".env"
    legacy_path.parent.mkdir()
    legacy_path.write_text(
        "LANGCHAIN_PROVIDER=openrouter\nTUSHARE_TOKEN=legacy-token\n",
        encoding="utf-8",
    )

    response = client.put(
        "/settings/llm",
        json={
            "provider": "deepseek",
            "model_name": "deepseek-v4-pro",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-deepseek-test",
        },
    )

    assert response.status_code == 200
    canonical_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "LANGCHAIN_PROVIDER=deepseek" in canonical_text
    assert "TUSHARE_TOKEN=legacy-token" in canonical_text
    assert legacy_path.read_text(encoding="utf-8").startswith("LANGCHAIN_PROVIDER=openrouter")


def test_settings_write_permission_error_is_actionable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        provider_settings,
        "_write_env_values",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("denied")),
    )

    response = client.put(
        "/settings/llm",
        json={
            "provider": "deepseek",
            "model_name": "deepseek-v4-pro",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-deepseek-test",
        },
    )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Unable to save settings; check ownership and permissions for "
        "~/.vibe-trading/.env"
    )


def test_update_nvidia_settings_persists_provider_namespace(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.put(
        "/settings/llm",
        json={
            "provider": "nvidia",
            "model_name": "nvidia/nemotron-3-ultra-550b-a55b",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_key": "nvapi-test",
        },
    )

    assert response.status_code == 200
    assert response.json()["provider"] == "nvidia"
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "NVIDIA_API_KEY=nvapi-test" in env_text
    assert "NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1" in env_text


def test_get_data_source_settings_treats_placeholder_as_unconfigured(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.get("/settings/data-sources")

    assert response.status_code == 200
    body = response.json()
    assert body["tushare_token_configured"] is False
    assert body["tushare_token_hint"] is None
    assert body["baostock_supported"] is False
    assert body["baostock_installed"] is False
    assert not Path(body["env_path"]).is_absolute()
    assert body["env_path"].endswith(".env")
    assert not (tmp_path / ".env").exists()


def test_settings_response_never_exposes_configured_secret_hints(
    client: TestClient, tmp_path: Path,
) -> None:
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "LANGCHAIN_PROVIDER=openrouter",
                "OPENROUTER_API_KEY=or-secret-private-value",
                "TUSHARE_TOKEN=ts-secret-private-token",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    llm_response = client.get("/settings/llm")
    data_response = client.get("/settings/data-sources")

    assert llm_response.status_code == 200
    assert data_response.status_code == 200
    llm_body = llm_response.json()
    data_body = data_response.json()
    assert llm_body["api_key_configured"] is True
    assert llm_body["api_key_hint"] is None
    assert data_body["tushare_token_configured"] is True
    assert data_body["tushare_token_hint"] is None
    assert "or-secret-private-value" not in llm_response.text
    assert "or-s...alue" not in llm_response.text
    assert "ts-secret-private-token" not in data_response.text
    assert "ts-s...oken" not in data_response.text


def test_settings_reads_reject_remote_dev_mode_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_path = tmp_path / ".env"
    env_example = tmp_path / ".env.example"
    env_path.write_text(
        "\n".join(
            [
                "LANGCHAIN_PROVIDER=openrouter",
                "OPENROUTER_API_KEY=or-secret-value",
                "TUSHARE_TOKEN=ts-secret-token",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    env_example.write_text("LANGCHAIN_PROVIDER=openai\n", encoding="utf-8")
    monkeypatch.setattr(api_server, "ENV_PATH", env_path)
    monkeypatch.setattr(api_server, "ENV_EXAMPLE_PATH", env_example)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    remote_client = TestClient(api_server.app, client=("203.0.113.10", 50000))

    llm_response = remote_client.get("/settings/llm")
    data_source_response = remote_client.get("/settings/data-sources")

    assert llm_response.status_code == 403
    assert data_source_response.status_code == 403
    assert "or-s...alue" not in llm_response.text
    assert "ts-s...oken" not in data_source_response.text


def test_settings_reads_require_bearer_on_loopback_when_api_auth_key_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_path = tmp_path / ".env"
    env_example = tmp_path / ".env.example"
    env_path.write_text(
        "\n".join(
            [
                "LANGCHAIN_PROVIDER=openrouter",
                "OPENROUTER_API_KEY=or-secret-value",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    env_example.write_text("LANGCHAIN_PROVIDER=openai\n", encoding="utf-8")
    monkeypatch.setattr(api_server, "ENV_PATH", env_path)
    monkeypatch.setattr(api_server, "ENV_EXAMPLE_PATH", env_example)
    monkeypatch.setenv("API_AUTH_KEY", "settings-secret")
    local_client = TestClient(api_server.app, client=("127.0.0.1", 50000))

    unauthenticated_response = local_client.get("/settings/llm")
    authenticated_response = local_client.get(
        "/settings/llm",
        headers={"Authorization": "Bearer settings-secret"},
    )

    # GHSA-7wgj: a configured key gates settings reads even on loopback (the
    # bundled frontend sends the bearer once the key is stored in Settings).
    assert unauthenticated_response.status_code == 401
    assert authenticated_response.status_code == 200
    assert authenticated_response.json()["api_key_configured"] is True
    assert authenticated_response.json()["api_key_hint"] is None
    assert "or-secret-value" not in authenticated_response.text
    assert "or-s...alue" not in authenticated_response.text


def test_update_data_source_settings_persists_tushare_token(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.put(
        "/settings/data-sources",
        json={"tushare_token": "ts-secret-token"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["tushare_token_configured"] is True
    assert body["tushare_token_hint"] is None
    assert "ts-secret-token" not in response.text
    assert "ts-s...oken" not in response.text

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "TUSHARE_TOKEN=ts-secret-token" in env_text


def test_update_data_source_settings_persists_gildata_token(
    client: TestClient, tmp_path: Path,
) -> None:
    response = client.put(
        "/settings/data-sources",
        json={"gildata_token": "gd-secret-token"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["gildata_token_configured"] is True
    assert body["gildata_token_hint"] is None
    assert "gd-secret-token" not in response.text
    assert "gd-s...oken" not in response.text

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "GILDATA_TOKEN=gd-secret-token" in env_text

    cleared = client.put(
        "/settings/data-sources", json={"clear_gildata_token": True},
    )
    assert cleared.status_code == 200
    assert cleared.json()["gildata_token_configured"] is False


def test_desktop_secure_mode_never_persists_injected_tushare_token(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    monkeypatch.setenv("TUSHARE_TOKEN", "dpapi-tushare-token")

    response = client.put("/settings/data-sources", json={})

    assert response.status_code == 200
    assert response.json()["tushare_token_configured"] is True
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "dpapi-tushare-token" not in env_text
    assert "TUSHARE_TOKEN=" in env_text


def test_settings_writes_reject_remote_dev_mode_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_example = tmp_path / ".env.example"
    env_path = tmp_path / ".env"
    env_example.write_text("LANGCHAIN_PROVIDER=openai\n", encoding="utf-8")
    monkeypatch.setattr(api_server, "ENV_PATH", env_path)
    monkeypatch.setattr(api_server, "ENV_EXAMPLE_PATH", env_example)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    remote_client = TestClient(api_server.app, client=("203.0.113.10", 50000))

    response = remote_client.put(
        "/settings/data-sources",
        json={"tushare_token": "ts-secret-token"},
    )

    assert response.status_code == 403
    assert not env_path.exists()


def test_update_settings_writes_env_file_with_0600_mode(
    client: TestClient, tmp_path: Path,
) -> None:
    """A Web-UI settings write must leave agent/.env owner-read/write only."""
    response = client.put(
        "/settings/data-sources",
        json={"tushare_token": "ts-secret-token"},
    )

    assert response.status_code == 200
    mode = (tmp_path / ".env").stat().st_mode & 0o777
    if os.name != "nt":
        assert mode == 0o600


def test_atomic_write_secret_is_crash_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash during the replace must not corrupt or truncate the secret file,
    nor leave a stray temp file holding the secret behind."""
    from src.config import dotenv as helpers

    target = tmp_path / ".env"
    target.write_text("OLD=1\n", encoding="utf-8")

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("simulated crash before commit")

    patch_module_os(monkeypatch, helpers, replace=_boom)

    with pytest.raises(OSError):
        helpers._atomic_write_secret(target, "NEW=2\n")

    # Original content is intact — the swap never happened.
    assert target.read_text(encoding="utf-8") == "OLD=1\n"
    # No half-written temp secret left in the directory.
    assert list(tmp_path.glob(".env.*")) == []


def test_atomic_write_secret_creates_0600_file(tmp_path: Path) -> None:
    """Fresh secret files are created owner-only via the atomic path."""
    from src.config import dotenv as helpers

    target = tmp_path / ".env"
    helpers._atomic_write_secret(target, "KEY=value\n")

    assert target.read_text(encoding="utf-8") == "KEY=value\n"
    if os.name != "nt":
        assert (target.stat().st_mode & 0o777) == 0o600


def test_atomic_write_secret_supports_platforms_without_fchmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows must be able to persist Web UI settings without ``os.fchmod``."""
    from src.config import dotenv as helpers

    monkeypatch.delattr(helpers.os, "fchmod", raising=False)
    target = tmp_path / ".env"

    helpers._atomic_write_secret(target, "KEY=value\n")

    assert target.read_text(encoding="utf-8") == "KEY=value\n"


# ---------------------------------------------------------------------------
# Per-market source-order overrides (MARKET_DATA_ORDER_*)
# ---------------------------------------------------------------------------


@pytest.fixture()
def _reset_source_order_env():
    """Scrub order overrides from the process env and restore default chains.

    The PUT handler hot-applies overrides into os.environ and the registry;
    both must return to defaults so later tests see pristine chains.
    """
    from backtest.loaders import registry

    yield
    for key in [k for k in list(os.environ) if k.startswith("MARKET_DATA_ORDER_")]:
        os.environ.pop(key, None)
    registry.refresh_source_order_overrides()


def test_get_data_source_settings_lists_default_source_orders(
    client: TestClient,
    _reset_source_order_env,
) -> None:
    response = client.get("/settings/data-sources")

    assert response.status_code == 200
    entries = response.json()["source_orders"]
    orders = {entry["market"]: entry for entry in entries}
    assert set(orders) == {
        "a_share", "us_equity", "hk_equity", "india_equity", "kr_equity", "jp_equity",
        "ca_equity", "ar_equity", "br_equity", "vietnam_equity", "uk_equity", "taiwan_equity", "europe_equity",
        "crypto", "futures", "fund", "macro", "forex", "index",
    }
    a_share = orders["a_share"]
    assert a_share["env_var"] == "MARKET_DATA_ORDER_A_SHARE"
    assert a_share["override"] is None
    assert a_share["override_invalid"] is False
    assert a_share["effective_order"] == a_share["default_order"]
    assert a_share["default_order"][0] == "tencent"
    uk_equity = orders["uk_equity"]
    assert uk_equity["env_var"] == "MARKET_DATA_ORDER_UK_EQUITY"
    assert uk_equity["default_order"][0] == "yahoo"


def test_update_source_orders_persists_and_hot_applies(
    client: TestClient,
    tmp_path: Path,
    _reset_source_order_env,
) -> None:
    from backtest.loaders import registry

    response = client.put(
        "/settings/data-sources",
        json={
            "source_orders": [
                {
                    "market": "a_share",
                    "order": [
                        "tushare", "tencent", "eastmoney",
                        "baostock", "yahoo", "akshare", "local",
                    ],
                },
            ],
        },
    )

    assert response.status_code == 200
    entry = next(
        e for e in response.json()["source_orders"] if e["market"] == "a_share"
    )
    # Response reports the new effective order...
    assert entry["effective_order"][0] == "tushare"
    assert entry["override"] is not None
    assert entry["override"][0] == "tushare"
    # ...persisted to the dotenv...
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "MARKET_DATA_ORDER_A_SHARE=tushare,tencent,eastmoney" in env_text
    # ...synced into the running process env...
    assert os.environ.get("MARKET_DATA_ORDER_A_SHARE", "").startswith("tushare,")
    # ...and hot-applied to the live registry chain.
    assert registry.FALLBACK_CHAINS["a_share"][0] == "tushare"


def test_update_source_orders_reset_clears_override(
    client: TestClient,
    tmp_path: Path,
    _reset_source_order_env,
) -> None:
    from backtest.loaders import registry

    put = client.put(
        "/settings/data-sources",
        json={
            "source_orders": [
                {
                    "market": "a_share",
                    "order": [
                        "tushare", "tencent", "eastmoney",
                        "baostock", "yahoo", "akshare", "local",
                    ],
                },
            ],
        },
    )
    assert put.status_code == 200

    reset = client.put(
        "/settings/data-sources",
        json={"source_orders": [{"market": "a_share", "order": None}]},
    )

    assert reset.status_code == 200
    entry = next(
        e for e in reset.json()["source_orders"] if e["market"] == "a_share"
    )
    assert entry["override"] is None
    assert entry["effective_order"] == entry["default_order"]
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "MARKET_DATA_ORDER_A_SHARE=\n" in env_text  # cleared, not deleted
    assert registry.FALLBACK_CHAINS["a_share"] == entry["default_order"]


def test_update_source_orders_rejects_non_permutation(
    client: TestClient,
    tmp_path: Path,
    _reset_source_order_env,
) -> None:
    response = client.put(
        "/settings/data-sources",
        json={"source_orders": [{"market": "crypto", "order": ["okx", "binance"]}]},
    )

    assert response.status_code == 400
    assert "permutation" in response.json()["detail"]
    # Rejected before anything was persisted.
    assert not (tmp_path / ".env").exists()


def test_update_source_orders_rejects_unknown_market(
    client: TestClient,
    tmp_path: Path,
    _reset_source_order_env,
) -> None:
    response = client.put(
        "/settings/data-sources",
        json={"source_orders": [{"market": "mars_equity", "order": ["okx"]}]},
    )

    assert response.status_code == 400
    assert "Unknown market" in response.json()["detail"]
    assert not (tmp_path / ".env").exists()


def test_claude_cli_model_list_skips_base_url_checks_and_reports_effort_levels(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.providers import claude_cli

    observed: dict[str, bool] = {}

    def fake_list(*, refresh: bool = False):
        observed["refresh"] = refresh
        return [
            claude_cli.ClaudeCliModel("claude-sonnet-4-6", ("low", "medium", "high", "max")),
            claude_cli.ClaudeCliModel("claude-haiku-4-5-20251001", ()),
        ]

    monkeypatch.setattr(claude_cli, "list_claude_cli_models", fake_list)
    response = client.post(
        "/settings/llm/models", json={"provider": "claude-cli", "refresh": True}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["models"] == [
        "claude-opus-5-5",
        "claude-sonnet-4-6",
        "claude-haiku-4-5-20251001",
    ]
    assert body["source"] == "provider"
    assert body["effort_levels"] == {
        "claude-sonnet-4-6": ["low", "medium", "high", "max"],
        "claude-haiku-4-5-20251001": [],
    }
    assert observed == {"refresh": True}


def test_claude_cli_model_list_falls_back_when_cli_is_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.providers import claude_cli

    def failing_list(*, refresh: bool = False):
        raise RuntimeError("claude model list unavailable")

    monkeypatch.setattr(claude_cli, "list_claude_cli_models", failing_list)
    response = client.post("/settings/llm/models", json={"provider": "claude-cli"})

    assert response.status_code == 200
    body = response.json()
    assert body["models"] == ["claude-opus-5-5"]
    assert body["warning_code"] == "model_list_unavailable"
    assert body["effort_levels"] is None


def _llm_update(provider: str, model: str, effort: str) -> dict:
    return {
        "provider": provider,
        "model_name": model,
        "base_url": "",
        "temperature": 0.0,
        "timeout_seconds": 120,
        "max_retries": 2,
        "reasoning_effort": effort,
    }


@pytest.mark.parametrize(
    ("effort", "status_code"), [("xhigh", 200), ("", 200), ("none", 400)]
)
def test_claude_cli_effort_is_validated_against_cli_levels(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    effort: str,
    status_code: int,
) -> None:
    from src.providers import claude_cli

    monkeypatch.setattr(claude_cli, "get_claude_cli_auth_status", lambda: (True, "claude.ai"))
    response = client.put(
        "/settings/llm", json=_llm_update("claude-cli", "claude-opus-5-5", effort)
    )

    assert response.status_code == status_code
    if status_code == 200:
        # "" leaves the level unset, so the model's own default applies.
        assert response.json()["reasoning_effort"] == effort
        if effort:
            env_text = (tmp_path / ".env").read_text(encoding="utf-8")
            assert f"LANGCHAIN_REASONING_EFFORT={effort}" in env_text


def test_other_providers_still_reject_xhigh(client: TestClient) -> None:
    payload = _llm_update("openrouter", "deepseek/deepseek-v4-pro", "xhigh")
    payload["base_url"] = "https://openrouter.ai/api/v1"

    response = client.put("/settings/llm", json=payload)

    assert response.status_code == 400


def test_codex_model_discovery_uses_fixed_oauth_catalog_not_form_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = []

    async def fake_catalog(provider):
        called.append(provider.name)
        return settings_routes.LLMModelsResponse(
            provider=provider.name,
            models=["openai-codex/gpt-6-sol"],
            source="provider",
            model_labels={"openai-codex/gpt-6-sol": "GPT-6 Sol"},
            effort_levels={"openai-codex/gpt-6-sol": ["low", "medium", "ultra"]},
            default_effort_levels={"openai-codex/gpt-6-sol": "medium"},
        )

    monkeypatch.setattr(settings_routes, "_list_openai_codex_models", fake_catalog)
    response = client.post(
        "/settings/llm/models",
        json={
            "provider": "openai-codex",
            "base_url": "https://untrusted.example/should-not-receive-token",
            "api_key": "untrusted-form-value",
        },
    )
    assert response.status_code == 200
    assert called == ["openai-codex"]
    assert response.json()["models"] == ["openai-codex/gpt-6-sol"]
    assert response.json()["model_labels"]["openai-codex/gpt-6-sol"] == "GPT-6 Sol"
    assert response.json()["effort_levels"]["openai-codex/gpt-6-sol"] == ["low", "medium", "ultra"]
    assert response.json()["default_effort_levels"]["openai-codex/gpt-6-sol"] == "medium"


def test_gildata_upgrade_and_feature_isolation(client, monkeypatch, tmp_path):
    """An old token grants none of the four capabilities until individually enabled."""
    from src.config.gildata_features import FEATURES_ENV
    from src.tools import gildata_identity
    from src.tools.gildata_fin_query_tool import GildataFinQueryTool
    from src.tools.gildata_stock_selection_tool import GildataStockSelectionTool
    from src.tools import gildata_srv
    from unittest.mock import Mock

    monkeypatch.delenv(FEATURES_ENV, raising=False)
    monkeypatch.setenv("GILDATA_TOKEN", "old-token")
    (tmp_path / ".env").write_text("GILDATA_TOKEN=old-token\n")
    vendor = Mock(return_value=[])
    monkeypatch.setattr(gildata_identity, "_call_tool_results", vendor)
    monkeypatch.setattr(gildata_srv, "_call_srv", vendor)
    url = "/settings/data-sources"
    assert client.get(url).json()["gildata_features"] == []
    from backtest.loaders.gildata_loader import DataLoader

    retained_tool = GildataFinQueryTool()
    for index, feature in enumerate([None, "symbol_search", "fin_query", "stock_selection", "shannon", "market_quotes", None]):
        if index:
            selected = [feature] if feature else []
            response = client.put(url, json={"gildata_features": selected})
            assert response.status_code == 200
            assert response.json()["gildata_features"] == selected
            assert f"{FEATURES_ENV}={feature or ''}\n" in (tmp_path / ".env").read_text()
        assert DataLoader().is_available() == (feature == "market_quotes")
        assert retained_tool.check_available() == (feature == "fin_query")
        assert GildataStockSelectionTool.check_available() == (feature == "stock_selection")
        before = vendor.call_count
        gildata_identity.search_candidates("AAPL", 5)
        assert vendor.call_count == before + (feature == "symbol_search")
        assert client.get("/api/shannon/status").json()["configured"] == (feature == "shannon")
        if feature != "shannon":
            assert client.get("/api/shannon/catalog").status_code == 503
            assert client.post("/api/shannon/diagnosis", json={
                "holdings": [{"code": "600000.SH"}]
            }).status_code == 503
        if feature != "fin_query":
            assert '"ok": false' in retained_tool.execute(query="revenue")
        if feature != "stock_selection":
            assert '"ok": false' in GildataStockSelectionTool().execute(query="top stocks")
        assert vendor.call_count == before + (feature == "symbol_search")
    assert client.put(url, json={"gildata_features": ["*"]}).status_code == 422


def test_order_only_put_preserves_environment_tokens_and_resets_process_override(
    client, tmp_path, monkeypatch, _reset_source_order_env
):
    from backtest.loaders import registry

    (tmp_path / ".env").write_text("TUSHARE_TOKEN=\nGILDATA_TOKEN=\n")
    for key in ("TUSHARE_TOKEN", "GILDATA_TOKEN"):
        monkeypatch.setenv(key, "process-only")
    monkeypatch.setenv("MARKET_DATA_ORDER_INDEX", "local")
    for order in (None, ["local", "yfinance", "yahoo"]):
        result = client.put("/settings/data-sources", json={"source_orders": [{"market": "index", "order": order}]})
        assert result.status_code == 200
        assert os.environ.get("MARKET_DATA_ORDER_INDEX") == (",".join(order) if order else None)
        assert registry.get_source_order_override("index") == order
        assert os.environ["TUSHARE_TOKEN"] == os.environ["GILDATA_TOKEN"] == "process-only"
        for response in (result, client.get("/settings/data-sources")):
            assert response.json()["tushare_token_configured"] and response.json()["gildata_token_configured"]
            assert "process-only" not in response.text
        assert "process-only" not in (tmp_path / ".env").read_text()


def test_saved_order_migration_matches_runtime_but_new_orders_are_strict(
    client, tmp_path, monkeypatch, _reset_source_order_env
):
    from src.setup_status import _data

    for suffix, invalid in ((",gildata", False), (",gildata,gildata", True)):
        value = "local,yfinance,yahoo" + suffix
        (tmp_path / ".env").write_text(f"MARKET_DATA_ORDER_INDEX={value}\n")
        monkeypatch.setenv("MARKET_DATA_ORDER_INDEX", value)
        entries = client.get("/settings/data-sources").json()["source_orders"]
        entry = next(e for e in entries if e["market"] == "index")
        assert entry["override"] == value.split(",")
        assert entry["override_invalid"] is invalid
        assert (_data()[0] == "incomplete") is invalid
        if not invalid:
            assert entry["effective_order"] == ["local", "yfinance", "yahoo"]
        payload = {"source_orders": [{"market": "index", "order": value.split(",")}]}
        assert client.put("/settings/data-sources", json=payload).status_code == 400


def test_passive_oauth_checks_do_not_trigger_refresh(client, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.providers import openai_codex
    from src.setup_status import _model

    config = {"LANGCHAIN_PROVIDER": "openai-codex", "LANGCHAIN_MODEL_NAME": "openai-codex/example"}
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in config.items()))
    token = SimpleNamespace(access="example", refresh="example", account_id="example", expires=0)
    monkeypatch.setattr(openai_codex, "_build_codex_token_storage", lambda: SimpleNamespace(load=lambda: token))
    monkeypatch.setattr(openai_codex, "_get_codex_token", lambda: pytest.fail("active login check"))
    assert _model() == ("unavailable", "login_not_checked")
    assert client.get("/settings/llm").json()["api_key_configured"] is False
    token.expires = 4000000000000
    assert _model()[0] == "configured"
    assert client.get("/settings/llm").json()["api_key_configured"] is True


def test_saved_endpoint_never_uses_another_providers_key(client, monkeypatch):
    from src.setup_status import _model

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL",
                "LANGCHAIN_PROVIDER", "LANGCHAIN_MODEL_NAME"):
        monkeypatch.delenv(key, raising=False)
    first = {"provider": "openai", "model_name": "gpt-4.1", "api_key": "synthetic-one"}
    assert client.put("/settings/llm", json=first).status_code == 200
    second = {"provider": "openrouter", "model_name": "deepseek/deepseek-v4-pro"}
    result = client.put("/settings/llm", json=second)
    assert result.status_code == 200 and not result.json()["api_key_configured"]
    assert provider_settings.resolve_config().api_key == ""
    assert _model() == ("missing", "credentials_required")
    assert client.put("/settings/llm", json={**second, "api_key": "synthetic-two"}).status_code == 200
    assert provider_settings.resolve_config().api_key == "synthetic-two"
    assert client.put("/settings/llm", json={**second, "clear_api_key": True}).status_code == 200
    assert provider_settings.resolve_config().api_key == ""
    assert os.environ["OPENAI_API_KEY"] == "synthetic-one"


def test_named_key_does_not_inherit_an_unrelated_endpoint():
    env = {"OPENAI_BASE_URL": "https://other.invalid/v1", "OPENAI_API_KEY": "other"}
    creds = provider_settings.get_llm_credentials("openrouter", None, environment={**env, "OPENROUTER_API_KEY": "own"})
    assert creds["api_key"] == "own" and creds["base_url"] == "https://openrouter.ai/api/v1"
    local = provider_settings.get_llm_credentials("ollama", None, environment=env)
    assert local["api_key"] == "ollama" and local["base_url"] != env["OPENAI_BASE_URL"]


def test_current_example_is_never_a_usable_key(client, monkeypatch, tmp_path):
    from src.setup_status import _model

    example = Path(__file__).parents[1] / ".env.example"
    monkeypatch.setattr(api_server, "ENV_EXAMPLE_PATH", example)
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for key in ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    saved = client.get("/settings/llm").json()
    assert saved["provider"] == "openrouter" and not saved["api_key_configured"]
    result = client.put("/settings/llm", json={"provider": saved["provider"], "model_name": saved["model_name"]})
    assert not result.json()["api_key_configured"]
    assert "sk-or-...here" not in (tmp_path / ".env").read_text()
    assert _model() == ("missing", "credentials_required")
    (tmp_path / ".env").write_bytes(example.read_bytes())
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-...here")
    assert not client.get("/settings/llm").json()["api_key_configured"]
    assert _model() == ("missing", "credentials_required")


def test_explicit_openai_gateway_wins_over_model_inference(client, monkeypatch):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    payload = {"provider": "deepseek", "model_name": "deepseek-v4-pro", "api_key": "synthetic-one"}
    assert client.put("/settings/llm", json=payload).status_code == 200
    second = {**payload, "provider": "openai", "base_url": "https://proxy.invalid/v1", "api_key": "synthetic-two"}
    saved = client.put("/settings/llm", json=second)
    config = provider_settings.resolve_config()
    assert saved.json()["base_url"] == config.base_url == second["base_url"]
    assert config.api_key == second["api_key"]


@pytest.mark.parametrize("process_key", [False, True])
def test_legacy_pair_survives_unchanged_model_save(client, monkeypatch, tmp_path, process_key):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    values = dict(LANGCHAIN_PROVIDER="deepseek", LANGCHAIN_MODEL_NAME="deepseek-v4-pro",
                  OPENAI_BASE_URL="https://legacy.invalid/v1", OPENAI_API_KEY="synthetic-key")
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    path = tmp_path / ".env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items() if not process_key or k != "OPENAI_API_KEY"))
    saved = client.get("/settings/llm").json()
    assert saved["api_key_configured"] and saved["base_url"] == values["OPENAI_BASE_URL"]
    form = {k: saved[k] for k in ("provider", "model_name", "base_url")}
    observed = []

    async def discover(provider, *, base_url, api_key, disable_proxy):
        observed.append(api_key)
        return settings_routes.LLMModelsResponse(provider=provider.name, models=[], source="provider")

    monkeypatch.setattr(settings_routes, "_list_provider_models", discover)
    for url in (saved["base_url"], "https://api.deepseek.com/v1"):
        assert client.post("/settings/llm/models", json={"provider": "deepseek", "base_url": url}).status_code == 200
    assert observed == ["synthetic-key", ""]
    equivalent = client.put("/settings/llm", json={**form, "base_url": saved["base_url"] + "/"})
    assert equivalent.json()["api_key_configured"]
    assert provider_settings.resolve_config().api_key == "synthetic-key"
    assert client.put("/settings/llm", json={**form, "temperature": 0.3}).json()["api_key_configured"]
    assert provider_settings.resolve_config().api_key == "synthetic-key"
    assert "DEEPSEEK_BASE_URL" not in path.read_text()
    assert ("synthetic-key" in path.read_text()) is not process_key
    new_form = {**form, "base_url": "https://new.invalid/v1"}
    before = path.read_bytes()
    assert client.put("/settings/llm", json=new_form).status_code == 400
    assert path.read_bytes() == before
    assert provider_settings.resolve_config().api_key == "synthetic-key"
    changed = client.put("/settings/llm", json={**new_form, "clear_api_key": True})
    assert changed.is_success and not changed.json()["api_key_configured"]
    assert provider_settings.resolve_config().api_key == ""


@pytest.mark.parametrize("process_only", [False, True])
def test_switching_from_legacy_gateway_preserves_its_own_connection(client, monkeypatch, tmp_path, process_only):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    values = dict(LANGCHAIN_PROVIDER="deepseek", LANGCHAIN_MODEL_NAME="deepseek-v4-pro",
                  OPENAI_BASE_URL="https://legacy.invalid/v1", OPENAI_API_KEY="test-old")
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    file = tmp_path / ".env"
    if not process_only:
        file.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    saved = client.get("/settings/llm").json()
    assert saved["provider"] == "deepseek" and saved["base_url"] == values["OPENAI_BASE_URL"]
    result = client.put("/settings/llm", json={"provider": "openai", "model_name": "gpt-4.1",
                                               "base_url": "https://api.openai.com/v1"})
    assert result.status_code == 200 and not result.json()["api_key_configured"]
    assert result.json()["saved_base_urls"]["deepseek"] == values["OPENAI_BASE_URL"]
    assert not provider_settings.resolve_config().api_key
    assert ("test-old" in file.read_text()) is not process_only
    if not process_only:
        restarted = provider_settings.resolve_config(environment=provider_settings._read_env_values(file))
        assert not restarted.api_key
    result = client.put("/settings/llm", json={"provider": "deepseek", "model_name": "deepseek-v4-pro"})
    assert result.status_code == 200 and result.json()["api_key_configured"]
    resolved = provider_settings.resolve_config()
    assert (resolved.api_key, resolved.base_url) == ("test-old", "https://legacy.invalid/v1")


@pytest.mark.parametrize(("provider", "alias"), [("openai", "OPENAI_API_BASE"), ("anthropic", "ANTHROPIC_API_URL")])
def test_settings_use_the_same_legacy_service_alias_as_the_client(client, tmp_path, monkeypatch, provider, alias):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    env = {"LANGCHAIN_PROVIDER": provider, "LANGCHAIN_MODEL_NAME": "gateway-model",
           alias: "https://gateway.invalid/v1", f"{provider.upper()}_API_KEY": "synthetic-key"}
    monkeypatch.delenv(f"{provider.upper()}_BASE_URL", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    saved = client.get("/settings/llm").json()
    assert saved["base_url"] == saved["saved_base_urls"][provider] == env[alias]
    form = {k: saved[k] for k in ("provider", "model_name", "base_url")}
    assert client.put("/settings/llm", json={**form, "temperature": 0.2}).status_code == 200
    assert provider_settings.resolve_config().base_url == env[alias]


@pytest.mark.parametrize(("label", "name"), [
    ("kimi", "moonshot"), ("nvidia-nim", "nvidia"), ("", "deepseek"),
])
def test_legacy_selection_round_trip(client, monkeypatch, tmp_path, label, name):
    from src.setup_status import _model

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    option = settings_routes.LLM_PROVIDER_BY_NAME[name]
    for field in ("LANGCHAIN_PROVIDER", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE", option.base_url_env):
        monkeypatch.delenv(field, raising=False)
    env = {"LANGCHAIN_MODEL_NAME": option.default_model, option.api_key_env: "synthetic-key"}
    if label:
        env["LANGCHAIN_PROVIDER"] = label
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert _model()[0] == "configured"
    before = provider_settings.resolve_config()
    saved = client.get("/settings/llm").json()
    assert saved["provider"] == name and saved["api_key_configured"]
    form = {k: saved[k] for k in ("provider", "model_name", "base_url")}
    assert client.put("/settings/llm", json={**form, "temperature": 0.2}).status_code == 200
    after = provider_settings.resolve_config()
    assert before.api_key == after.api_key == "synthetic-key"
    assert before.base_url == after.base_url == option.default_base_url
    assert "synthetic-key" not in (tmp_path / ".env").read_text()


@pytest.mark.parametrize("has_key", [True, False])
def test_desktop_legacy_switch_requires_only_encrypted_key_migration(client, tmp_path, monkeypatch, has_key):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "deepseek")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://legacy.invalid/v1")
    if has_key:
        monkeypatch.setenv("OPENAI_API_KEY", "synthetic-legacy")
    saved = client.put("/settings/llm", json={"provider": "openai", "model_name": "gpt-4.1"})
    if has_key:
        assert saved.status_code == 400 and "Restart Desktop" in saved.json()["detail"]
        assert not (tmp_path / ".env").exists()
    else:
        assert saved.status_code == 200 and not saved.json()["api_key_configured"]
        assert saved.json()["saved_base_urls"]["deepseek"] == "https://legacy.invalid/v1"


@pytest.mark.parametrize("legacy_pair", [False, True])
def test_first_data_save_preserves_cwd_model_without_promoting_other_secrets(
    client, tmp_path, monkeypatch, legacy_pair
):
    from src.setup_status import _model

    cwd = tmp_path / "project" / ".env"
    cwd.parent.mkdir()
    key = "OPENAI_API_KEY" if legacy_pair else "DEEPSEEK_API_KEY"
    base = "OPENAI_BASE_URL" if legacy_pair else "DEEPSEEK_BASE_URL"
    contents = (
        "LANGCHAIN_PROVIDER=deepseek\nLANGCHAIN_MODEL_NAME=deepseek-v4-pro\n"
        f"{key}=saved-example\n{base}=https://gateway.invalid/v1\n"
        "ANTHROPIC_API_KEY=unrelated-key\nDATABASE_PASSWORD=unrelated-password\n"
    )
    cwd.write_text(contents)
    candidates = [api_server.ENV_PATH, api_server.LEGACY_ENV_PATH, cwd]
    monkeypatch.setattr(provider_settings, "_ENV_CANDIDATES", candidates)
    monkeypatch.setattr(provider_settings, "_dotenv_loaded", False)
    for field in ("LANGCHAIN_PROVIDER", "LANGCHAIN_MODEL_NAME", "OPENAI_API_KEY", "OPENAI_BASE_URL",
                  "OPENAI_API_BASE", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(field, raising=False)
    monkeypatch.setenv(key, "process-only")
    assert provider_settings.resolve_config().api_key == "process-only"
    assert client.get("/settings/llm").json()["provider"] == "deepseek"

    response = client.put("/settings/data-sources", json={"tushare_token": "saved-data"})
    assert response.status_code == 200
    assert cwd.read_text() == contents
    saved = api_server.ENV_PATH.read_text()
    assert "process-only" not in saved and "unrelated" not in saved
    assert provider_settings.resolve_config().api_key == "process-only"

    for field in provider_settings._read_env_values(cwd).keys() | {"TUSHARE_TOKEN"}:
        os.environ.pop(field, None)
    monkeypatch.setattr(provider_settings, "_dotenv_loaded", False)
    assert _model()[0] == "configured"
    config = provider_settings.resolve_config()
    assert (config.provider, config.model) == ("deepseek", "deepseek-v4-pro")
    assert (config.api_key, config.base_url) == ("saved-example", "https://gateway.invalid/v1")
    assert os.environ["TUSHARE_TOKEN"] == "saved-data"


def test_first_model_save_preserves_cwd_data_settings(client, tmp_path, monkeypatch):
    from src.config.gildata_features import feature_available

    cwd = tmp_path / "project.env"
    cwd.write_text("GILDATA_TOKEN=synthetic\nVIBE_TRADING_GILDATA_FEATURES=market_quotes\n"
                   "MARKET_DATA_ORDER_INDEX=local,yfinance,yahoo\nOPENAI_API_KEY=project-only\n")
    monkeypatch.setattr(provider_settings, "_ENV_CANDIDATES", [api_server.ENV_PATH, api_server.LEGACY_ENV_PATH, cwd])
    monkeypatch.setattr(provider_settings, "_dotenv_loaded", False)
    provider_settings.current_settings()
    saved = client.put("/settings/llm", json={"provider": "ollama", "model_name": "example"})
    assert saved.status_code == 200
    assert "project-only" not in api_server.ENV_PATH.read_text()
    for field in provider_settings._read_env_values(cwd):
        os.environ.pop(field, None)
    monkeypatch.setattr(provider_settings, "_dotenv_loaded", False)
    assert provider_settings.current_settings()["MARKET_DATA_ORDER_INDEX"] == "local,yfinance,yahoo"
    assert feature_available("market_quotes")


def test_gildata_placeholder_stays_disabled_after_restart(client, monkeypatch):
    from src.config.gildata_features import feature_available
    from src.setup_status import _data

    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.setenv("GILDATA_TOKEN", "YOUR-GILDATA-TOKEN")
    monkeypatch.setenv("VIBE_TRADING_GILDATA_FEATURES", "market_quotes")
    monkeypatch.setattr(provider_settings, "_ENV_CANDIDATES", [api_server.ENV_PATH])
    monkeypatch.setattr(provider_settings, "_dotenv_loaded", False)
    assert not feature_available("market_quotes")
    for token, enabled in (("synthetic", True), ("'YOUR-GILDATA-TOKEN'", False)):
        saved = client.put("/settings/data-sources", json={
            "gildata_token": token, "gildata_features": ["market_quotes"]
        })
        assert saved.status_code == 200
        assert saved.json()["gildata_token_configured"] is enabled
        assert feature_available("market_quotes") is enabled
        assert "YOUR-GILDATA-TOKEN" not in api_server.ENV_PATH.read_text()
        for field in ("GILDATA_TOKEN", "VIBE_TRADING_GILDATA_FEATURES"):
            os.environ.pop(field, None)
        monkeypatch.setattr(provider_settings, "_dotenv_loaded", False)
        assert (_data()[0] == "configured") is enabled
        assert feature_available("market_quotes") is enabled


@pytest.mark.parametrize("bad", [
    {"base_url": "https://test:private@relay.invalid/v1"}, {"base_url": "https://relay.invalid:bad/v1"},
    {"api_key": "合成占位"}, {"api_key": "two words"},
])
def test_model_save_rejects_unusable_connection_before_persist(client, tmp_path, bad):
    payload = {"provider": "openai", "model_name": "gpt-4.1", "api_key": "synthetic"}
    result = client.put("/settings/llm", json={**payload, **bad})
    assert result.status_code == 400 and "private" not in result.text
    assert not (tmp_path / ".env").exists()


def test_preexisting_malformed_endpoint_redacted_on_read(client, monkeypatch):
    from src.setup_status import _model

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for k, v in dict(LANGCHAIN_PROVIDER="openai", LANGCHAIN_MODEL_NAME="gpt-4.1", OPENAI_API_KEY="synthetic",
                     OPENAI_BASE_URL="https://user:private@relay.invalid/v1").items():
        monkeypatch.setenv(k, v)
    assert _model()[0] != "configured"
    settings = client.get("/settings/llm")
    assert settings.status_code == 200 and "private" not in settings.text
    assert not settings.json()["api_key_configured"]


def test_gateway_key_stays_with_its_saved_address(client, monkeypatch):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    payload = {"provider": "openai", "model_name": "gpt-4.1", "base_url": "https://relay.invalid/v1"}
    assert client.put("/settings/llm", json={**payload, "api_key": "synthetic"}).status_code == 200
    observed = []

    async def discover(provider, *, base_url, api_key, disable_proxy):
        observed.append(api_key)
        return settings_routes.LLMModelsResponse(provider=provider.name, models=[], source="provider")

    monkeypatch.setattr(settings_routes, "_list_provider_models", discover)
    reset = {**payload, "base_url": "https://api.openai.com/v1"}
    assert client.post("/settings/llm/models", json={"provider": "openai", "base_url": reset["base_url"]}).is_success
    assert observed == [""]
    assert client.put("/settings/llm", json=reset).status_code == 400
    assert provider_settings.resolve_config().base_url == payload["base_url"]
    assert client.put("/settings/llm", json={**reset, "api_key": "synthetic-new"}).is_success
    assert provider_settings.resolve_config().api_key == "synthetic-new"


@pytest.mark.parametrize("variant", ["opencode-go", "opencode-zen"])
@pytest.mark.parametrize("desktop,dual", [(False, False), (True, False), (True, True), (False, True)])
def test_runtime_variant_settings_preserve_gateway(client, monkeypatch, variant, desktop, dual):
    from src.setup_status import _model

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for name in ("OPENCODE_API_KEY", "OPENCODE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    if desktop:
        monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    if dual:
        monkeypatch.setenv("OPENCODE_API_KEY", "synthetic-other")
        monkeypatch.setenv("OPENCODE_BASE_URL", "https://other.invalid/v1")
    env = dict(LANGCHAIN_PROVIDER=variant, LANGCHAIN_MODEL_NAME="glm-5.1",
               OPENAI_BASE_URL="https://relay.invalid/v1", OPENAI_API_KEY="synthetic")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    saved = client.get("/settings/llm").json()
    assert saved["provider"] == variant and saved["api_key_configured"]
    assert saved["base_url"] == env["OPENAI_BASE_URL"]
    assert saved["api_key_env"] == "OPENAI_API_KEY"
    assert _model()[0] == "configured"
    form = {k: saved[k] for k in ("provider", "model_name", "base_url")}
    assert client.put("/settings/llm", json={**form, "temperature": 0.2}).is_success
    after = provider_settings.resolve_config()
    assert (after.base_url, after.api_key) == (env["OPENAI_BASE_URL"], "synthetic")
    assert after.provider == variant
    assert client.get("/settings/llm").json()["api_key_configured"]


def test_desktop_bearer_token_is_a_vault_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "synthetic-credential")
    store = provider_settings.SettingsStore(tmp_path / ".env", tmp_path / "legacy", tmp_path / "example")
    store.path.write_text("ANTHROPIC_AUTH_TOKEN=synthetic-credential\n")
    assert store.persist({})["ANTHROPIC_AUTH_TOKEN"] == "synthetic-credential"
    assert "synthetic-credential" not in store.path.read_text()


@pytest.mark.parametrize("effort", ["none", "medium", "low", "high", "max"])
def test_model_effort_matches_client_for_official_and_gateway(client, monkeypatch, effort):
    from src.providers.selection import ModelSelectionError, validate_model_selection
    from src.setup_status import _model

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    model = "kimi-k3.1-pro"
    payload = dict(provider="moonshot", model_name=model, reasoning_effort=effort, api_key="synthetic")
    selection = dict(provider="moonshot", model=model, reasoning_effort=effort)
    rules = client.get("/settings/llm").json()["effort_rules"]["moonshot"]
    assert rules == {"prefixes": [model], "hosts": ["api.moonshot.ai"], "levels": ["low", "high", "max"]}
    for url in ("https://api.moonshot.ai/v1", "https://relay.invalid/v1"):
        env = dict(LANGCHAIN_PROVIDER="moonshot", LANGCHAIN_MODEL_NAME=model,
                   LANGCHAIN_REASONING_EFFORT=effort, MOONSHOT_BASE_URL=url, MOONSHOT_API_KEY="synthetic")
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        result = client.put("/settings/llm", json={**payload, "base_url": url})
        if url.startswith("https://api.moonshot.ai") and effort in {"none", "medium"}:
            assert result.status_code == 400
            assert _model()[0] == "incomplete"
            with pytest.raises(ModelSelectionError):
                validate_model_selection(selection, settings=env)
        else:
            assert result.status_code == 200
            assert _model()[0] == "configured"
            assert validate_model_selection(selection, settings=env)[0].reasoning_effort == effort


@pytest.mark.parametrize("suffix", ["?token=example-synthetic", "#example-synthetic"])
def test_endpoint_credentials_not_echoed_or_saved(client, tmp_path, monkeypatch, suffix):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    url = "https://relay.invalid/v1" + suffix
    values = dict(LANGCHAIN_PROVIDER="openai", LANGCHAIN_MODEL_NAME="gpt-5.5",
                  OPENAI_BASE_URL=url, OPENAI_API_KEY="synthetic-key")
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    saved = client.get("/settings/llm")
    assert "example-synthetic" not in saved.text
    assert not saved.json()["api_key_configured"]
    form = dict(provider="openai", model_name="gpt-5.5", base_url=url)
    for method, path in [(client.put, "/settings/llm"), (client.post, "/settings/llm/models")]:
        result = method(path, json=form)
        assert result.status_code == 400 and "example-synthetic" not in result.text


def test_anthropic_discovery_uses_auth_token_only_on_its_saved_endpoint(client, monkeypatch):
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "anthropic")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "claude-opus-4-6")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "example-bearer")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://relay.invalid/v1")
    observed = []

    async def discover(provider, *, base_url, api_key, disable_proxy):
        observed.append(api_key)
        return settings_routes.LLMModelsResponse(provider=provider.name, models=[], source="provider")

    monkeypatch.setattr(settings_routes, "_list_provider_models", discover)
    assert client.get("/settings/llm").json()["api_key_configured"]
    for base in ("https://relay.invalid/v1/", "https://other.invalid/v1"):
        response = client.post("/settings/llm/models", json={"provider": "anthropic", "base_url": base})
        assert response.status_code == 200 and "example-bearer" not in response.text
    assert observed == ["example-bearer", ""]


def test_desktop_change_endpoint_discards_process_key_before_restart(client, monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS", "1")
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "old-synthetic")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://old.invalid/v1")
    form = {"provider": "openai", "model_name": "gpt-5.5", "base_url": "https://changed.invalid/v1"}
    assert client.put("/settings/llm", json=form).status_code == 400
    changed = client.put("/settings/llm", json={**form, "clear_api_key": True})
    assert changed.status_code == 200
    assert not changed.json()["api_key_configured"]
    assert not os.getenv("OPENAI_API_KEY")
    assert "old-synthetic" not in (tmp_path / ".env").read_text()


def test_setup_and_settings_require_supported_oauth_endpoint(client, monkeypatch):
    from src import setup_status

    monkeypatch.setattr(setup_status, "local_oauth_configured", lambda: True)
    monkeypatch.setattr(settings_routes, "local_oauth_configured", lambda: True)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai-codex")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "openai-codex/gpt-6-sol")
    monkeypatch.setenv("OPENAI_CODEX_BASE_URL", "https://example.invalid/v1")
    assert setup_status._model()[0] == "incomplete"
    settings = client.get("/settings/llm").json()
    assert not settings["api_key_configured"] and "example.invalid" not in settings["base_url"]
    monkeypatch.setenv("OPENAI_CODEX_BASE_URL", "https://chatgpt.com/backend-api/codex/responses")
    assert setup_status._model()[0] == "configured"
    assert client.get("/settings/llm").json()["api_key_configured"]


def test_clear_anthropic_credentials_removes_both_auth_methods(client, tmp_path, monkeypatch):
    from src import setup_status

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    values = dict(LANGCHAIN_PROVIDER="anthropic", LANGCHAIN_MODEL_NAME="claude-opus-4-6",
                  ANTHROPIC_AUTH_TOKEN="example-bearer", ANTHROPIC_API_KEY="example-primary")
    for field, value in values.items():
        monkeypatch.setenv(field, value)
    path = tmp_path / ".env"
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    result = client.put("/settings/llm", json={
        "provider": "anthropic", "model_name": "claude-opus-4-6", "clear_api_key": True,
    })
    assert result.status_code == 200 and not result.json()["api_key_configured"]
    assert setup_status._model()[0] == "missing"
    config = provider_settings.resolve_config()
    assert not config.auth_token and not config.api_key
    assert "example-bearer" not in path.read_text() and "example-primary" not in path.read_text()


@pytest.mark.parametrize("empty", ["OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE"])
def test_empty_process_overrides_match_runtime_for_web_and_discovery(client, tmp_path, monkeypatch, empty):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    url_field = "OPENAI_API_BASE" if empty == "OPENAI_API_BASE" else "OPENAI_BASE_URL"
    values = {"LANGCHAIN_PROVIDER": "openai", "LANGCHAIN_MODEL_NAME": "gpt-5.5",
              "OPENAI_API_KEY": "synthetic-stored", url_field: "https://relay.invalid/v1"}
    (tmp_path / ".env").write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, "" if name == empty else value)
    config = provider_settings.resolve_config()
    response = client.get("/settings/llm").json()
    assert response["api_key_configured"] == bool(config.api_key)
    assert response["base_url"] == config.base_url
    observed = []

    async def discover(provider, *, base_url, api_key, disable_proxy):
        observed.append((base_url, api_key))
        return settings_routes.LLMModelsResponse(provider=provider.name, models=[], source="provider")

    monkeypatch.setattr(settings_routes, "_list_provider_models", discover)
    assert client.post("/settings/llm/models", json={"provider": "openai"}).status_code == 200
    assert observed == [(config.base_url, config.api_key)]


def test_glm_preserves_legacy_connection_on_temperature_save(client, monkeypatch):
    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    for name in ("ZHIPU_API_KEY", "ZHIPU_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    env = dict(LANGCHAIN_PROVIDER="glm", LANGCHAIN_MODEL_NAME="glm-5.1",
               OPENAI_BASE_URL="https://legacy.invalid/v1", OPENAI_API_KEY="synthetic")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    saved = client.get("/settings/llm").json()
    assert saved["provider"] == "glm" and saved["api_key_configured"]
    assert saved["base_url"] == env["OPENAI_BASE_URL"]
    form = {k: saved[k] for k in ("provider", "model_name", "base_url")}
    assert client.put("/settings/llm", json={**form, "temperature": 0.4}).is_success
    config = provider_settings.resolve_config()
    assert (config.base_url, config.api_key) == (env["OPENAI_BASE_URL"], "synthetic")


def test_diagnostics_reject_effort_from_previous_provider(client, monkeypatch):
    from src.setup_status import _model

    monkeypatch.setattr(provider_settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "gpt-5.5")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test")
    monkeypatch.setenv("LANGCHAIN_REASONING_EFFORT", "persistent")
    assert _model() == ("incomplete", "model_required")
    monkeypatch.setenv("LANGCHAIN_REASONING_EFFORT", "high")
    assert _model() == ("configured", "local_configuration")


@pytest.mark.parametrize("remaining", [240, -60])
def test_readiness_refreshes_codex_but_settings_are_passive(client, tmp_path, monkeypatch, remaining):
    import time
    from types import SimpleNamespace
    from src.providers import openai_codex as codex
    from src.setup_status import _model

    config = {"LANGCHAIN_PROVIDER": "openai-codex", "LANGCHAIN_MODEL_NAME": "openai-codex/example"}
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in config.items()))
    login = SimpleNamespace(access="sample", refresh="sample", account_id="demo", expires=int(time.time()) + remaining)
    storage = SimpleNamespace(load=lambda: login, get_token_path=lambda: tmp_path / "token.json")
    monkeypatch.setattr(codex, "_build_codex_token_storage", lambda: storage)
    calls = []

    def renew(old, origin):
        assert old is login and origin is storage
        calls.append(True)
        return SimpleNamespace(access="renewed", refresh="sample", account_id="demo", expires=int(time.time()) + 3600)

    monkeypatch.setattr(codex, "_refresh_codex_token", renew)
    assert (_model()[0] == "configured") is (remaining > 0)
    assert client.get("/settings/llm").json()["api_key_configured"] is (remaining > 0)
    assert not calls
    assert client.get("/ready").status_code == 200
    assert calls == [True]
    login.expires = 0

    def unavailable(*args):
        raise RuntimeError("synthetic-private-error")

    monkeypatch.setattr(codex, "_refresh_codex_token", unavailable)
    response = client.get("/ready")
    assert response.status_code == 503
    assert "synthetic-private-error" not in response.text
    assert client.get("/live").status_code == 200
