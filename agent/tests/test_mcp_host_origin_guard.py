"""Tests for network MCP transport hardening: Host/Origin guard (GHSA-p3c9) and API_AUTH_KEY auth.

The stdio transport is a private pipe and is not touched. The network
transports (``--transport sse`` / ``http``) bind a TCP port, so fastmcp
(which ships no host/origin or API-key auth protection) is wrapped with:

1. ``_parse_allowed_hosts`` — loopback-only default + comma parsing.
2. ``_origin_allowed`` — the Origin allow-list helper (browser-only guard).
3. ``_HostGuardMiddleware`` & ``_OriginGuardMiddleware`` — reject untrusted
   Host (400) and untrusted Origin (403).
4. ``_AuthGuardMiddleware`` — enforce key-first ``API_AUTH_KEY`` /
   ``VIBE_TRADING_API_KEY`` Bearer auth (401 on missing/invalid token,
   including loopback) and reject non-loopback peers (403) when unconfigured.
5. ``_require_network_bind_auth`` / ``main()`` — refuse non-loopback binds
   unless ``API_AUTH_KEY`` is configured.
"""

from __future__ import annotations

import asyncio
import sys
from unittest import mock

import pytest
import mcp_server
from src.config.accessor import reset_env_config
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient


@pytest.fixture(autouse=True)
def _clear_mcp_auth_env(monkeypatch: pytest.MonkeyPatch):
    """Isolate each test from host auth env vars and cached EnvConfig state."""
    for name in (
        "API_AUTH_KEY",
        "VIBE_TRADING_API_KEY",
        "VIBE_TRADING_TRUST_DOCKER_LOOPBACK",
        "VIBE_TRADING_MCP_ALLOWED_HOSTS",
    ):
        monkeypatch.delenv(name, raising=False)
    reset_env_config()
    yield
    reset_env_config()


# ---------------------------------------------------------------------------
# _parse_allowed_hosts
# ---------------------------------------------------------------------------


def test_parse_allowed_hosts_default_is_loopback_only():
    assert mcp_server._parse_allowed_hosts(None) == ["127.0.0.1", "::1", "localhost"]
    assert mcp_server._parse_allowed_hosts("") == ["127.0.0.1", "::1", "localhost"]
    assert mcp_server._parse_allowed_hosts("   ") == ["127.0.0.1", "::1", "localhost"]


def test_parse_allowed_hosts_parses_and_trims():
    assert mcp_server._parse_allowed_hosts("a.example.com, b.example.com") == [
        "a.example.com",
        "b.example.com",
    ]
    # Empty segments are dropped, whitespace stripped.
    assert mcp_server._parse_allowed_hosts("mcp.local, ,  ") == ["mcp.local"]


def test_parse_allowed_hosts_normalizes_entries():
    # Case-insensitive, IPv6 brackets stripped, wildcard forms pass through.
    assert mcp_server._parse_allowed_hosts("LOCALHOST, [::1], *.Example.COM, *") == [
        "localhost",
        "::1",
        "*.example.com",
        "*",
    ]


# ---------------------------------------------------------------------------
# _normalize_host
# ---------------------------------------------------------------------------


def test_normalize_host_strips_port_and_lowercases():
    assert mcp_server._normalize_host("LOCALHOST:8900") == "localhost"
    assert mcp_server._normalize_host("Example.COM") == "example.com"
    assert mcp_server._normalize_host("127.0.0.1:8900") == "127.0.0.1"


def test_normalize_host_handles_ipv6_forms():
    assert mcp_server._normalize_host("[::1]:8900") == "::1"
    assert mcp_server._normalize_host("[::1]") == "::1"
    # Bare IPv6 (no brackets) is kept whole, never split into a fake host:port.
    assert mcp_server._normalize_host("::1") == "::1"
    assert mcp_server._normalize_host("fe80::1%eth0") == "fe80::1%eth0"


# ---------------------------------------------------------------------------
# _origin_allowed
# ---------------------------------------------------------------------------


def test_origin_allowed_missing_origin_is_allowed():
    # Non-browser MCP clients (curl / Python SDK) never send Origin.
    hosts = ["127.0.0.1", "localhost"]
    assert mcp_server._origin_allowed(None, hosts) is True
    assert mcp_server._origin_allowed("", hosts) is True


def test_origin_allowed_matches_allow_list():
    hosts = ["127.0.0.1", "localhost"]
    assert mcp_server._origin_allowed("http://localhost:8900", hosts) is True
    assert mcp_server._origin_allowed("http://127.0.0.1", hosts) is True


def test_origin_allowed_rejects_foreign_and_unparseable():
    hosts = ["127.0.0.1", "localhost"]
    assert mcp_server._origin_allowed("http://evil.example.com", hosts) is False
    assert mcp_server._origin_allowed("https://attacker.test:443", hosts) is False
    # A present-but-hostless Origin is rejected (fail closed).
    assert mcp_server._origin_allowed("null", hosts) is False


def test_origin_allowed_supports_wildcard():
    hosts = ["*.example.com"]
    assert mcp_server._origin_allowed("http://api.example.com", hosts) is True
    assert mcp_server._origin_allowed("http://example.com", hosts) is True
    assert mcp_server._origin_allowed("http://example.org", hosts) is False
    assert mcp_server._origin_allowed("http://evil.test", ["*"]) is True


# ---------------------------------------------------------------------------
# Fully wired ASGI app (real FastMCP network transport)
# ---------------------------------------------------------------------------


def test_network_app_rejects_untrusted_host():
    # Build the real hardened streamable-http app. TrustedHostMiddleware
    # short-circuits an untrusted Host before the MCP session handler runs, so
    # no lifespan/session-manager startup is needed to observe the rejection.
    app = mcp_server._build_network_app("streamable-http", ["127.0.0.1", "localhost"])
    client = TestClient(app)
    resp = client.post("/mcp", headers={"host": "evil.example.com"})
    assert resp.status_code == 400  # TrustedHostMiddleware "Invalid host header"


def test_network_app_rejects_untrusted_origin():
    app = mcp_server._build_network_app("streamable-http", ["127.0.0.1", "localhost"])
    client = TestClient(app)
    resp = client.post(
        "/mcp",
        headers={"host": "127.0.0.1:8900", "origin": "http://evil.example.com"},
    )
    assert resp.status_code == 403  # _OriginGuardMiddleware rejection


# ---------------------------------------------------------------------------
# Accepted path — exercises the exact middleware objects on a light app so a
# valid loopback request is NOT rejected by either guard (no MCP session churn).
# ---------------------------------------------------------------------------


def _guarded_probe_app(allowed_hosts):
    async def _ok(_request):
        return PlainTextResponse("ok")

    return Starlette(
        routes=[Route("/mcp", _ok, methods=["POST"])],
        middleware=mcp_server._security_middleware(allowed_hosts),
    )


def test_loopback_host_and_origin_accepted():
    client = TestClient(_guarded_probe_app(["127.0.0.1", "localhost"]))
    # Good host, matching origin.
    resp = client.post(
        "/mcp", headers={"host": "127.0.0.1:8900", "origin": "http://127.0.0.1:8900"}
    )
    assert resp.status_code == 200
    assert resp.text == "ok"
    # Good host, no origin header (non-browser client).
    resp = client.post("/mcp", headers={"host": "localhost:8900"})
    assert resp.status_code == 200


def test_env_override_extends_allow_list():
    hosts = mcp_server._parse_allowed_hosts("mcp.internal.test")
    client = TestClient(_guarded_probe_app(hosts))
    resp = client.post(
        "/mcp",
        headers={"host": "mcp.internal.test", "origin": "http://mcp.internal.test"},
    )
    assert resp.status_code == 200
    # Loopback is no longer implicitly trusted once an explicit list is set.
    resp = client.post("/mcp", headers={"host": "127.0.0.1:8900"})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# IPv6 / case handling in the wired host guard
# ---------------------------------------------------------------------------


def test_ipv6_loopback_accepted_by_default_list():
    """`--host ::1` deployments must not 400 every request (Starlette did)."""
    client = TestClient(_guarded_probe_app(mcp_server._parse_allowed_hosts(None)))
    resp = client.post("/mcp", headers={"host": "[::1]:8900"})
    assert resp.status_code == 200
    resp = client.post("/mcp", headers={"host": "::1"})
    assert resp.status_code == 200


def test_ipv6_env_entry_accepts_bracketed_host():
    """An env entry of `[::1]` or `::1` must actually match (no `*` needed)."""
    for entry in ("[::1]", "::1"):
        hosts = mcp_server._parse_allowed_hosts(entry)
        client = TestClient(_guarded_probe_app(hosts))
        resp = client.post("/mcp", headers={"host": "[::1]:8900"})
        assert resp.status_code == 200, entry


def test_host_matching_is_case_insensitive():
    client = TestClient(_guarded_probe_app(["127.0.0.1", "localhost"]))
    resp = client.post("/mcp", headers={"host": "LOCALHOST:8900"})
    assert resp.status_code == 200


def test_host_guard_still_rejects_untrusted():
    client = TestClient(_guarded_probe_app(mcp_server._parse_allowed_hosts(None)))
    resp = client.post("/mcp", headers={"host": "evil.example.com"})
    assert resp.status_code == 400
    # A missing Host header fails closed.
    resp = client.post("/mcp", headers={"host": ""})
    assert resp.status_code == 400


def test_host_guard_wildcard_semantics_unchanged():
    client = TestClient(_guarded_probe_app(["*.example.com"]))
    assert client.post("/mcp", headers={"host": "api.example.com"}).status_code == 200
    assert client.post("/mcp", headers={"host": "example.com"}).status_code == 200
    assert client.post("/mcp", headers={"host": "example.org"}).status_code == 400
    client = TestClient(_guarded_probe_app(["*"]))
    assert client.post("/mcp", headers={"host": "anything.example.org"}).status_code == 200


# ---------------------------------------------------------------------------
# API_AUTH_KEY authentication & non-loopback peer restrictions (SEC-02)
# ---------------------------------------------------------------------------


def _set_api_key(monkeypatch: pytest.MonkeyPatch, value: str = "mcp-secret", env_var: str = "API_AUTH_KEY") -> None:
    monkeypatch.setenv(env_var, value)
    reset_env_config()


def test_auth_guard_rejects_loopback_without_bearer_when_key_configured(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_api_key(monkeypatch)
    client = TestClient(_guarded_probe_app(["127.0.0.1", "localhost"]), client=("127.0.0.1", 50000))
    resp = client.post("/mcp", headers={"host": "127.0.0.1:8900"})
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"


def test_auth_guard_rejects_wrong_scheme_wrong_token_and_query_param(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_api_key(monkeypatch, "mcp-secret")
    client = TestClient(_guarded_probe_app(["127.0.0.1", "localhost"]), client=("127.0.0.1", 50000))
    headers_base = {"host": "127.0.0.1:8900"}

    # Wrong bearer token
    assert client.post("/mcp", headers={**headers_base, "authorization": "Bearer wrong"}).status_code == 401
    # Non-bearer scheme
    assert client.post("/mcp", headers={**headers_base, "authorization": "Basic bWNwOnNlY3JldA=="}).status_code == 401
    # Empty bearer token
    assert client.post("/mcp", headers={**headers_base, "authorization": "Bearer   "}).status_code == 401
    # Query-string api_key is never accepted
    assert client.post("/mcp?api_key=mcp-secret", headers=headers_base).status_code == 401


def test_auth_guard_handles_non_ascii_and_duplicate_authorization_headers(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_api_key(monkeypatch, "mcp-secret")
    app = _guarded_probe_app(["127.0.0.1", "localhost"])

    async def _call_asgi(headers: list[tuple[bytes, bytes]]) -> int:
        status_holder: list[int] = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                status_holder.append(message["status"])

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8900),
        }
        await app(scope, receive, send)
        return status_holder[0]

    # Non-ASCII bytes in Authorization must return 401 (never 500 TypeError)
    assert asyncio.run(
        _call_asgi([(b"host", b"127.0.0.1:8900"), (b"authorization", b"Bearer \xff\xfe")])
    ) == 401
    # Duplicate Authorization headers must fail closed with 401
    assert asyncio.run(
        _call_asgi(
            [
                (b"host", b"127.0.0.1:8900"),
                (b"authorization", b"Bearer mcp-secret"),
                (b"authorization", b"Bearer decoy"),
            ]
        )
    ) == 401


@pytest.mark.parametrize("env_var", ["API_AUTH_KEY", "VIBE_TRADING_API_KEY"])
def test_auth_guard_accepts_valid_bearer_for_loopback_and_remote_clients(
    monkeypatch: pytest.MonkeyPatch, env_var: str
):
    _set_api_key(monkeypatch, "mcp-secret", env_var=env_var)
    app = _guarded_probe_app(["127.0.0.1", "mcp.internal.test"])

    local_client = TestClient(app, client=("127.0.0.1", 50000))
    resp = local_client.post(
        "/mcp",
        headers={"host": "127.0.0.1:8900", "authorization": "Bearer mcp-secret"},
    )
    assert resp.status_code == 200

    remote_client = TestClient(app, client=("203.0.113.10", 50000))
    resp = remote_client.post(
        "/mcp",
        headers={"host": "mcp.internal.test", "authorization": "bearer mcp-secret"},
    )
    assert resp.status_code == 200


def test_auth_guard_rejects_remote_peer_when_key_unset():
    app = _guarded_probe_app(["*"])
    remote_client = TestClient(app, client=("203.0.113.10", 50000))
    resp = remote_client.post(
        "/mcp",
        headers={"host": "127.0.0.1:8900", "x-forwarded-for": "127.0.0.1"},
    )
    assert resp.status_code == 403
    assert "API_AUTH_KEY" in resp.json()["detail"]


@pytest.mark.parametrize(
    "transport, method, path",
    [
        ("streamable-http", "post", "/mcp"),
        ("sse", "get", "/sse"),
    ],
)
def test_real_network_apps_enforce_auth_and_loopback_restrictions(
    monkeypatch: pytest.MonkeyPatch, transport: str, method: str, path: str
):
    app = mcp_server._build_network_app(transport, ["127.0.0.1", "localhost"])

    # Keyless remote peer -> 403
    remote = TestClient(app, client=("203.0.113.10", 50000))
    resp = getattr(remote, method)(path, headers={"host": "127.0.0.1:8900"})
    assert resp.status_code == 403

    # Key configured, missing Authorization header on loopback -> 401
    _set_api_key(monkeypatch, "real-app-secret")
    local = TestClient(app, client=("127.0.0.1", 50000))
    resp = getattr(local, method)(path, headers={"host": "127.0.0.1:8900"})
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"


# ---------------------------------------------------------------------------
# Startup non-loopback bind refusal (SEC-02)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost", "LOCALHOST"],
)
def test_require_network_bind_auth_allows_loopback_without_key(host: str):
    mcp_server._require_network_bind_auth(host)


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "192.168.1.5", "example.com", ""],
)
def test_require_network_bind_auth_refuses_non_loopback_without_key(host: str):
    with pytest.raises(RuntimeError, match="API_AUTH_KEY"):
        mcp_server._require_network_bind_auth(host)


def test_require_network_bind_auth_refuses_whitespace_only_key(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_api_key(monkeypatch, "   ")
    with pytest.raises(RuntimeError, match="API_AUTH_KEY"):
        mcp_server._require_network_bind_auth("0.0.0.0")


@pytest.mark.parametrize("env_var", ["API_AUTH_KEY", "VIBE_TRADING_API_KEY"])
def test_require_network_bind_auth_allows_non_loopback_with_key(
    monkeypatch: pytest.MonkeyPatch, env_var: str
):
    _set_api_key(monkeypatch, "bind-secret", env_var=env_var)
    mcp_server._require_network_bind_auth("0.0.0.0")
    mcp_server._require_network_bind_auth("::")


def test_auth_guard_passes_non_http_lifespan_scope_through(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_api_key(monkeypatch, "mcp-secret")
    seen_scopes: list[str] = []

    async def _inner(scope, receive, send):
        seen_scopes.append(scope["type"])

    middleware = mcp_server._AuthGuardMiddleware(_inner)

    async def _noop(*_args, **_kwargs):
        return None

    asyncio.run(middleware({"type": "lifespan"}, _noop, _noop))
    assert seen_scopes == ["lifespan"]


@pytest.mark.parametrize(
    "transport, host",
    [
        ("http", "0.0.0.0"),
        ("sse", "0.0.0.0"),
        ("http", "::"),
        ("sse", "192.168.1.10"),
    ],
)
def test_main_refuses_non_loopback_network_start_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    transport: str,
    host: str,
):
    monkeypatch.setattr(
        sys, "argv", ["vibe-trading-mcp", "--transport", transport, "--host", host]
    )
    monkeypatch.setattr("src.providers.settings._ensure_dotenv", lambda: None)
    monkeypatch.setattr(mcp_server, "_get_registry", lambda: None)

    with mock.patch("uvicorn.run") as fake_uvicorn:
        with pytest.raises(SystemExit) as exc_info:
            mcp_server.main()

    assert exc_info.value.code == 2
    assert "API_AUTH_KEY" in capsys.readouterr().err
    fake_uvicorn.assert_not_called()


def test_main_allows_non_loopback_network_start_with_api_key(
    monkeypatch: pytest.MonkeyPatch,
):
    _set_api_key(monkeypatch, "startup-secret")
    monkeypatch.setattr(
        sys,
        "argv",
        ["vibe-trading-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "8911"],
    )
    monkeypatch.setattr("src.providers.settings._ensure_dotenv", lambda: None)
    monkeypatch.setattr(mcp_server, "_get_registry", lambda: None)

    with mock.patch("uvicorn.run") as fake_uvicorn:
        mcp_server.main()

    fake_uvicorn.assert_called_once()
    _, kwargs = fake_uvicorn.call_args
    assert kwargs["host"] == "0.0.0.0"
    assert kwargs["port"] == 8911


def test_main_stdio_transport_unaffected_by_bind_auth(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        sys, "argv", ["vibe-trading-mcp", "--transport", "stdio", "--host", "0.0.0.0"]
    )
    monkeypatch.setattr("src.providers.settings._ensure_dotenv", lambda: None)
    monkeypatch.setattr(mcp_server, "_get_registry", lambda: None)
    ran = False

    def _fake_stdio():
        nonlocal ran
        ran = True

    monkeypatch.setattr(mcp_server.mcp, "run", _fake_stdio)
    mcp_server.main()
    assert ran is True
