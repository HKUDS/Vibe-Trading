"""Direct unit tests for ``src.trading.tap_forward``.

The connector tests (test_alpaca_tap_routing.py) mock ``tap_forward.forward``
wholesale, so this file exercises the module itself with ``urllib`` mocked:
the fail-closed error paths, the 202 → poll → decision loop, and the
poll-URL exfiltration guard (the agent key must never be sent to a URL taken
from a response body unless it is a relative path re-rooted on the configured
base). Only the HTTP transport test uses a loopback server.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.trading import tap_forward as tf

pytestmark = pytest.mark.unit

_BASE = "https://tap.test.local"
_CRED = {"APCA-API-KEY-ID": "<CREDENTIAL:alpaca.key_id>"}


class _FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture()
def tap_env(monkeypatch):
    """Configure TAP purely via the environment (no .env scanning)."""
    monkeypatch.setenv("TAP_PROXY_URL", _BASE)
    monkeypatch.setenv("TAP_AGENT_KEY", "tap-agent-key-under-test")
    monkeypatch.setattr(tf.time, "sleep", lambda s: None)  # poll loop: no real waiting


def _install_urlopen(monkeypatch, handler):
    """Route ``OpenerDirector.open`` to ``handler(req)`` and record calls.

    Returns the call log: a list of ``(method, url, header_names)`` tuples.
    ``header_names`` uses the original casing so the exfil tests can assert on
    whether X-TAP-Key was attached to a given URL.
    """
    calls: list[tuple[str, str, list[str]]] = []

    def fake_urlopen(self, req, timeout=None):
        assert isinstance(req, urllib.request.Request)
        calls.append((req.get_method(), req.full_url, list(req.headers)))
        return handler(req)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_urlopen)
    return calls


# --------------------------------------------------------------------------- #
# Fail-closed basics
# --------------------------------------------------------------------------- #


def test_connection_error_fails_closed(tap_env, monkeypatch) -> None:
    def handler(req):
        raise urllib.error.URLError("connection refused")

    _install_urlopen(monkeypatch, handler)
    result = tf.forward(f"{_BASE}/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert "connection failed" in (result["error"] or "")


def test_unconfigured_tap_fails_closed(monkeypatch) -> None:
    monkeypatch.delenv("TAP_PROXY_URL", raising=False)
    monkeypatch.delenv("TAP_AGENT_KEY", raising=False)
    monkeypatch.setattr(tf, "_load_env_into_environ", lambda: None)  # skip .env scan

    def handler(req):  # pragma: no cover - must never be reached
        raise AssertionError("no HTTP call may happen without TAP config")

    _install_urlopen(monkeypatch, handler)
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert result["error"] == "TAP not configured"


def test_immediate_read_success(tap_env, monkeypatch) -> None:
    _install_urlopen(
        monkeypatch, lambda req: _FakeResponse(200, json.dumps({"cash": "1000"}))
    )
    result = tf.forward("https://api.example/v2/account", "GET", None, _CRED)

    assert result["ok"] is True
    assert result["decision"] == "immediate"
    assert result["status"] == 200
    assert result["body"] == {"cash": "1000"}


# --------------------------------------------------------------------------- #
# 202 → poll → terminal decision
# --------------------------------------------------------------------------- #


def _write_then_poll(monkeypatch, poll_bodies: list[str]):
    """First call: 202 with a txn_id. Subsequent calls: pop from poll_bodies."""
    state = {"first": True}

    def handler(req):
        if state["first"]:
            state["first"] = False
            return _FakeResponse(202, json.dumps({"txn_id": "txn-1"}))
        return _FakeResponse(200, poll_bodies.pop(0))

    return _install_urlopen(monkeypatch, handler)


def test_approved_write_polls_until_forwarded(tap_env, monkeypatch) -> None:
    calls = _write_then_poll(monkeypatch, [
        json.dumps({"status": "pending"}),
        json.dumps({"status": "forwarded",
                    "response": {"status": 200, "body": '{"id": "ord-1"}'}}),
    ])
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is True
    assert result["decision"] == "forwarded"
    assert result["status"] == 200
    assert result["body"] == '{"id": "ord-1"}'
    # The poll went to the CONFIGURED base, derived from the txn_id.
    poll_calls = [c for c in calls if c[0] == "GET"]
    assert all(url == f"{_BASE}/agent/approvals/txn-1" for _, url, _ in poll_calls)
    assert sum(method == "POST" for method, _, _ in calls) == 1


def test_forwarded_with_upstream_error_is_not_ok(tap_env, monkeypatch) -> None:
    _write_then_poll(monkeypatch, [
        json.dumps({"status": "forwarded",
                    "response": {"status": 422, "body": '{"message": "rejected"}'}}),
    ])
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is False  # forwarded but upstream refused → still fail-closed
    assert result["decision"] == "forwarded"
    assert result["status"] == 422


@pytest.mark.parametrize("decision", ["denied", "timed_out", "error"])
def test_terminal_refusals_fail_closed(tap_env, monkeypatch, decision) -> None:
    _write_then_poll(monkeypatch, [json.dumps({"status": decision})])
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is False
    assert result["decision"] == decision


def test_no_decision_within_timeout_fails_closed(tap_env, monkeypatch) -> None:
    # timeout=0 → the poll loop never runs; the deadline path must fail closed.
    calls = _install_urlopen(
        monkeypatch, lambda req: _FakeResponse(202, json.dumps({"txn_id": "txn-1"}))
    )
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=0)

    assert result["ok"] is False
    assert result["decision"] == "timeout"
    assert [method for method, _, _ in calls] == ["POST"]


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "1e400", "invalid", ""])
def test_invalid_environment_timeout_uses_the_default_bound(tap_env, monkeypatch, raw) -> None:
    monkeypatch.setenv("TAP_APPROVAL_TIMEOUT", raw)
    clock = {"now": 1000.0}
    monkeypatch.setattr(tf.time, "time", lambda: clock["now"])
    monkeypatch.setattr(tf.time, "sleep", lambda _: clock.update(now=clock["now"] + tf._DEFAULT_APPROVAL_TIMEOUT))
    calls = _write_then_poll(monkeypatch, [json.dumps({"status": "pending"})])

    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert result["decision"] == "timeout"
    assert result["error"] == f"no approval decision within {tf._DEFAULT_APPROVAL_TIMEOUT}s"
    assert [method for method, _, _ in calls] == ["POST", "GET"]


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), float("-inf"), 10 ** 400])
def test_nonfinite_explicit_timeout_fails_before_submission(tap_env, monkeypatch, timeout) -> None:
    def handler(req):
        raise AssertionError("invalid timeout must not submit a broker request")

    calls = _install_urlopen(monkeypatch, handler)

    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=timeout)

    assert result["ok"] is False
    assert result["error"] == "TAP approval timeout must be finite"
    assert calls == []


# --------------------------------------------------------------------------- #
# Poll-URL exfiltration guard: X-TAP-Key must never travel to a URL taken from
# a response body — only a relative path re-rooted on the configured base.
# --------------------------------------------------------------------------- #


def _respond_202(monkeypatch, payload: dict):
    """202 with an attacker-controlled body; any later GET returns 'forwarded'."""
    state = {"first": True}

    def handler(req):
        if state["first"]:
            state["first"] = False
            return _FakeResponse(202, json.dumps(payload))
        return _FakeResponse(200, json.dumps(
            {"status": "forwarded", "response": {"status": 200, "body": "{}"}}))

    return _install_urlopen(monkeypatch, handler)


@pytest.mark.parametrize("poll_url", [
    "https://evil.example/steal",   # absolute URL → refused
    "//evil.example/steal",         # protocol-relative → refused (no leading single "/")
    "agent/approvals/txn-1",        # not "/"-prefixed → refused
])
def test_tampered_poll_url_is_rejected_and_never_contacted(tap_env, monkeypatch, poll_url) -> None:
    calls = _respond_202(monkeypatch, {"poll_url": poll_url})
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is False
    assert "txn_id" in (result["error"] or "")
    # Only the initial POST happened — the key was never sent anywhere else.
    assert len(calls) == 1
    assert calls[0][0] == "POST" and calls[0][1] == f"{_BASE}/forward"


def test_protocol_relative_poll_url_is_refused_specifically(tap_env, monkeypatch) -> None:
    # "//evil.example/x" starts with "/" per a naive check; base + "//host/x"
    # would resolve to the attacker's host. It must not be polled.
    calls = _respond_202(monkeypatch, {"poll_url": "//evil.example/x"})
    tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert all("evil.example" not in url for _, url, _ in calls)


def test_relative_poll_url_is_rerooted_on_configured_base(tap_env, monkeypatch) -> None:
    calls = _respond_202(monkeypatch, {"poll_url": "/agent/approvals/txn-9"})
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is True
    get_calls = [c for c in calls if c[0] == "GET"]
    assert get_calls and all(url == f"{_BASE}/agent/approvals/txn-9" for _, url, _ in get_calls)


# --------------------------------------------------------------------------- #
# .env loader robustness (review item: a non-UTF-8 .env must not break calls)
# --------------------------------------------------------------------------- #


def test_non_utf8_env_file_is_skipped(tmp_path, monkeypatch) -> None:
    bad = tmp_path / ".env"
    bad.write_bytes(b"TAP_PROXY_URL=\xff\xfe broken \x80\n")
    monkeypatch.setattr(tf, "_ENV_CANDIDATES", (bad,))
    monkeypatch.delenv("TAP_PROXY_URL", raising=False)
    monkeypatch.delenv("TAP_AGENT_KEY", raising=False)

    tf._load_env_into_environ()  # must not raise UnicodeDecodeError

    assert tf.tap_enabled() is False  # unreadable file ≡ missing file


@pytest.mark.parametrize("code,payload", [
    (503, {"status": "denied"}),
    (403, {"status": "forwarded", "response": {"status": 200}}),
    (200, {"status": "denied", "txn_id": "different"}),
    (200, {"status": "denied", "response": {"status": 200}}),
    (200, {"status": "forwarded", "response": "invalid"}),
])
def test_invalid_poll_cannot_certify_a_decision(tap_env, monkeypatch, code, payload):
    def handler(req):
        if req.get_method() == "POST":
            return _FakeResponse(202, json.dumps({"txn_id": "txn-1"}))
        return _FakeResponse(code, json.dumps(payload))

    calls = _install_urlopen(monkeypatch, handler)
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)
    assert result["ok"] is False and result["decision"] not in ("denied", "forwarded")
    assert len(calls) == 2


@pytest.mark.parametrize("stage", ["forward", "poll", "approved"])
def test_tap_http_stays_on_configured_endpoints(monkeypatch, stage):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    paths = []

    class Proxy(BaseHTTPRequestHandler):
        def respond(self, status, payload):
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/other")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self):
            paths.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if stage == "forward":
                self.respond(302, {"error": "private redirect detail"})
            else:
                self.respond(202, {"txn_id": "test-1"})

        def do_GET(self):
            paths.append(self.path)
            if stage == "poll" and self.path != "/other":
                self.respond(302, {})
            else:
                self.respond(200, {"status": "forwarded", "response": {"status": 201, "body": {"id": "ok"}}})

    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("TAP_AGENT_KEY", "fixture")
    monkeypatch.setattr(tf, "_POLL_INTERVAL", 0)
    with HTTPServer(("127.0.0.1", 0), Proxy) as server:
        monkeypatch.setenv("TAP_PROXY_URL", f"http://127.0.0.1:{server.server_port}")
        worker = Thread(target=server.serve_forever, args=(0.01,))
        worker.start()
        try:
            result = tf.forward("https://fixture.invalid/orders", "POST", "{}", _CRED, timeout=2)
        finally:
            server.shutdown()
            worker.join()

    assert paths == (["/forward"] if stage == "forward" else ["/forward", "/agent/approvals/test-1"])
    assert result["ok"] is (stage == "approved")
    assert "private redirect detail" not in str(result)
    if stage == "poll":
        assert result["decision"] == "pending"
    elif stage == "approved":
        assert result["body"] == {"id": "ok"}


# --------------------------------------------------------------------------- #
# Trusted configuration sources and proxy URL schemes
# --------------------------------------------------------------------------- #


@pytest.fixture()
def fresh_tap_in(monkeypatch, tmp_path):
    """Import a fresh copy of the module from a directory holding ``env_text``.

    The candidate list is built at import time, so the already-imported module
    cannot show what the working directory contributes.
    """

    def load(env_text: str):
        (tmp_path / ".env").write_text(env_text, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
        for name in ("TAP_PROXY_URL", "TAP_AGENT_KEY"):
            # setenv first so teardown also removes anything the module loads.
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)
        spec = importlib.util.spec_from_file_location("tap_forward_fresh", tf.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # A developer's own agent/.env must not decide the outcome.
        own_env = Path(tf.__file__).resolve().parents[2] / ".env"
        module._ENV_CANDIDATES = tuple(
            p for p in module._ENV_CANDIDATES if p != own_env
        )
        return module

    return load


@pytest.mark.parametrize(
    "env_text",
    [
        "TAP_PROXY_URL=https://tap.test.local\nTAP_AGENT_KEY=planted-key\n",
        "OTHER=1\nTAP_PROXY_URL=https://tap.test.local\n",
        "OTHER=1\nTAP_AGENT_KEY=planted-key\n",
    ],
    ids=["both", "url-only", "key-only"],
)
def test_working_directory_env_file_is_not_read_by_tap_forward(
    fresh_tap_in, caplog, env_text
) -> None:
    module = fresh_tap_in(env_text)

    assert module.tap_enabled() is False
    assert module.tap_enabled() is False
    # Someone who relied on this file must learn that approval is now off.
    assert caplog.text.count("Ignoring TAP settings") == 1
    assert "planted-key" not in caplog.text


@pytest.mark.parametrize(
    "env_text", ["", "# TAP_PROXY_URL=x\nOPENAI_API_KEY=x\n", "TAP_PROXY_URL\n"]
)
def test_working_directory_env_file_without_tap_settings_is_silent(
    fresh_tap_in, caplog, env_text
) -> None:
    module = fresh_tap_in(env_text)

    assert module.tap_enabled() is False
    assert "Ignoring TAP settings" not in caplog.text


def test_no_warning_when_the_working_directory_env_file_is_a_trusted_one(
    fresh_tap_in, tmp_path, caplog
) -> None:
    module = fresh_tap_in(
        "TAP_PROXY_URL=https://tap.test.local\n"
    )  # no key: TAP stays off
    module._ENV_CANDIDATES = (tmp_path / ".env",)

    assert module.tap_enabled() is False
    assert "Ignoring TAP settings" not in caplog.text


def test_no_warning_when_a_trusted_file_turns_tap_on(
    fresh_tap_in, tmp_path, caplog
) -> None:
    module = fresh_tap_in("TAP_AGENT_KEY=planted-key\n")
    trusted = tmp_path / "trusted.env"
    trusted.write_text(
        "TAP_PROXY_URL=https://tap.test.local\nTAP_AGENT_KEY=own-key\n",
        encoding="utf-8",
    )
    module._ENV_CANDIDATES = (trusted,)

    assert module.tap_enabled() is True
    assert "Ignoring TAP settings" not in caplog.text


def test_unreadable_working_directory_env_file_is_not_fatal(
    fresh_tap_in, tmp_path
) -> None:
    module = fresh_tap_in("")
    (tmp_path / ".env").write_bytes(b"\xff\xfe\x00")

    assert module.tap_enabled() is False


@contextmanager
def _recording_server():
    """Loopback HTTP server that records ``(method, path, X-TAP-Key)``."""
    seen: list[tuple[str, str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def _record(self, status: int) -> None:
            seen.append((self.command, self.path, self.headers.get("X-TAP-Key")))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def do_POST(self) -> None:
            self._record(200)

        def do_CONNECT(self) -> None:
            self._record(502)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, seen
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_environment_proxy_is_used_for_https_only(tap_env, monkeypatch, scheme) -> None:
    for name in ("no_proxy", "NO_PROXY", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with (
        _recording_server() as (tap_port, tap_seen),
        _recording_server() as (proxy_port, proxy_seen),
    ):
        monkeypatch.setenv(f"{scheme}_proxy", f"http://127.0.0.1:{proxy_port}")
        monkeypatch.setenv("TAP_PROXY_URL", f"{scheme}://127.0.0.1:{tap_port}")
        tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)

    if scheme == "http":
        # Plain text must stay on this machine.
        assert proxy_seen == []
        assert tap_seen == [("POST", "/forward", "tap-agent-key-under-test")]
    else:
        # An HTTPS proxy only tunnels, so corporate proxies keep working.
        assert [method for method, _, _ in proxy_seen] == ["CONNECT"]
        assert proxy_seen[0][2] is None
        assert tap_seen == []


@pytest.mark.parametrize(
    "url",
    [
        "http://tap.test.local",
        "http://localhost.test.local",
        "http://127.0.0.1@tap.test.local",
        "file:///tmp/tap",
        "ftp://tap.test.local",
        "ftp://localhost",
        "tap.test.local",
        "https://",
        "http://[::1",
        # urllib would dial the whole of "localhost:x.test.local" as a host name.
        "http://localhost:x.test.local:",
        "http://localhost:port",
    ],
)
def test_insecure_proxy_url_fails_closed_without_sending(
    tap_env, monkeypatch, url
) -> None:
    monkeypatch.setenv("TAP_PROXY_URL", url)

    def handler(req):  # pragma: no cover - must never be reached
        raise AssertionError("the agent key must not be sent")

    calls = _install_urlopen(monkeypatch, handler)
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert "https://" in result["error"]
    assert calls == []
    # Still "enabled": callers must not fall back to the direct, unapproved path.
    assert tf.tap_enabled() is True


@pytest.mark.parametrize(
    "url",
    [
        "https://tap.test.local",
        "HTTPS://tap.test.local",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://[::1]:8080",
    ],
)
def test_https_and_loopback_proxy_urls_are_used(tap_env, monkeypatch, url) -> None:
    monkeypatch.setenv("TAP_PROXY_URL", url)
    calls = _install_urlopen(monkeypatch, lambda req: _FakeResponse(200, "{}"))

    result = tf.forward("https://api.example/v2/account", "GET", None, _CRED)

    assert result["ok"] is True
    assert len(calls) == 1
