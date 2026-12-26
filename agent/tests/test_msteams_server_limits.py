"""Regression tests for SEC-35 (#2610) MS Teams webhook server bounds.

Covers:
1. Per-socket request timeout on stalled headers (Slowloris) and stalled body reads.
2. Overall wall-clock deadline on slow-trickle body reads.
3. Bounded concurrent request handling with clean HTTP 503 rejection when full,
   and slot recovery after active requests finish or time out.
4. Rejection of chunked requests without Content-Length (411) and oversized
   Content-Length (413) on live sockets.
"""

from __future__ import annotations

import asyncio
import contextlib
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest

from src.channels import msteams as msteams_mod
from src.channels.bus.queue import MessageBus
from src.channels.msteams import (
    MSTeamsChannel,
    MSTeamsConfig,
    _BoundedThreadingHTTPServer,
)


def _read_all(sock: socket.socket, *, timeout: float = 2.0) -> bytes:
    sock.settimeout(timeout)
    chunks: list[bytes] = []
    while True:
        try:
            data = sock.recv(4096)
        except (TimeoutError, ConnectionResetError):
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


@contextlib.contextmanager
def _running_msteams_channel(
    monkeypatch: pytest.MonkeyPatch,
    *,
    request_timeout_s: float = 0.25,
    max_concurrent_requests: int = 2,
):
    """Run MSTeamsChannel.start() on an ephemeral loopback port in a background loop."""
    monkeypatch.setattr(msteams_mod, "MSTEAMS_AVAILABLE", True)
    monkeypatch.setattr(msteams_mod, "MSTEAMS_REQUEST_TIMEOUT_S", request_timeout_s)
    monkeypatch.setattr(msteams_mod, "MSTEAMS_MAX_CONCURRENT_REQUESTS", max_concurrent_requests)

    loop = asyncio.new_event_loop()
    channel = MSTeamsChannel(
        MSTeamsConfig(
            enabled=True,
            app_id="app-id",
            app_password="app-password",
            host="127.0.0.1",
            port=0,
            path="/api/messages",
            validate_inbound_auth=False,
            allow_from=[],
        ),
        MessageBus(),
    )

    ready = threading.Event()
    port_box: list[int] = []
    start_task_box: list[asyncio.Task[None]] = []

    async def runner() -> None:
        task = asyncio.create_task(channel.start())
        start_task_box.append(task)
        deadline = time.monotonic() + 5.0
        while channel._server is None and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert channel._server is not None
        port_box.append(int(channel._server.server_address[1]))
        ready.set()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def shutdown() -> None:
        await channel.stop()
        if start_task_box:
            start_task_box[0].cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await start_task_box[0]

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    fut = asyncio.run_coroutine_threadsafe(runner(), loop)
    assert ready.wait(timeout=5.0), "MSTeams server did not start in time"
    try:
        yield channel, port_box[0]
    finally:
        asyncio.run_coroutine_threadsafe(shutdown(), loop).result(timeout=5.0)
        fut.result(timeout=5.0)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5.0)
        loop.close()


def test_stalled_body_read_times_out_with_408_and_frees_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client that declares Content-Length and stalls must time out cleanly."""
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=0.2, max_concurrent_requests=1
    ) as (_channel, port):
        start = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 100\r\n"
                b"\r\n"
                b'{"partial":'
            )
            response = _read_all(sock, timeout=2.0)
        elapsed = time.monotonic() - start

        assert b"408" in response
        assert elapsed < 1.5

        # The single concurrency slot must have been released so a valid request succeeds.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            body = b'{"type":"ping"}'
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"\r\n"
                + body
            )
            ok_resp = _read_all(sock, timeout=2.0)
        assert b"200" in ok_resp


def test_slow_trickle_body_hits_overall_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sending 1 byte repeatedly must still time out at request_timeout_s."""
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=0.25, max_concurrent_requests=2
    ) as (_channel, port):
        start = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 500\r\n"
                b"\r\n"
            )
            # Drip 1 byte every 60ms (each chunk is < timeout, but total exceeds 0.25s).
            # Stop dripping as soon as the server sends its timeout response.
            for _ in range(15):
                readable, _, _ = select.select([sock], [], [], 0.06)
                if readable:
                    break
                try:
                    sock.sendall(b"a")
                except OSError:
                    break
            response = _read_all(sock, timeout=2.0)
        elapsed = time.monotonic() - start

        assert b"408" in response
        assert elapsed < 1.5


def test_stalled_headers_slowloris_times_out_and_frees_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client that opens a socket and sends nothing must not pin a worker slot."""
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=0.2, max_concurrent_requests=1
    ) as (_channel, port):
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as idle_sock:
            # Server should close the idle socket after ~0.2s.
            data = _read_all(idle_sock, timeout=2.0)
            assert data == b""

        # Slot is free again.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 2\r\n"
                b"\r\n"
                b"{}"
            )
            ok_resp = _read_all(sock, timeout=2.0)
        assert b"200" in ok_resp


def test_slow_trickle_headers_slowloris_hits_overall_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sending one header line every <timeout must still abort at request_timeout_s."""
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=0.25, max_concurrent_requests=1
    ) as (_channel, port):
        start = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(b"POST /api/messages HTTP/1.1\r\nHost: localhost\r\n")
            for idx in range(15):
                readable, _, _ = select.select([sock], [], [], 0.08)
                if readable:
                    break
                try:
                    sock.sendall(f"X-Slow-{idx}: val\r\n".encode("ascii"))
                except OSError:
                    break
            _read_all(sock, timeout=2.0)
        elapsed = time.monotonic() - start

        # Must terminate near the 0.25s overall deadline, not 15 * 0.08s = 1.2s.
        assert elapsed < 0.7

        # The single worker slot must be free immediately for a valid request.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 2\r\n"
                b"\r\n"
                b"{}"
            )
            ok_resp = _read_all(sock, timeout=2.0)
        assert b"200" in ok_resp


def test_slow_trickle_request_line_hits_overall_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dripping 1 byte of the request line at a time must still hit request_timeout_s."""
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=0.25, max_concurrent_requests=1
    ) as (_channel, port):
        start = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            for ch in b"POST /api/messages HTTP/1.1\r\n":
                readable, _, _ = select.select([sock], [], [], 0.06)
                if readable:
                    break
                try:
                    sock.sendall(bytes([ch]))
                except OSError:
                    break
            _read_all(sock, timeout=2.0)
        elapsed = time.monotonic() - start

        assert elapsed < 0.7

        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 2\r\n"
                b"\r\n"
                b"{}"
            )
            ok_resp = _read_all(sock, timeout=2.0)
        assert b"200" in ok_resp


def test_bounded_server_caps_concurrency_with_503_and_recovers() -> None:
    """Excess concurrent connections receive 503 without spawning extra threads."""
    entered = threading.Barrier(2, timeout=3.0)
    release = threading.Event()
    active_now = 0
    max_observed = 0
    lock = threading.Lock()

    class BlockingHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            nonlocal active_now, max_observed
            with lock:
                active_now += 1
                max_observed = max(max_observed, active_now)
            try:
                entered.wait()
                release.wait(timeout=3.0)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            finally:
                with lock:
                    active_now -= 1

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = _BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        BlockingHandler,
        max_concurrent_requests=2,
        request_timeout_s=2.0,
    )
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        req_bytes = (
            b"POST /api/messages HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Length: 2\r\n"
            b"\r\n"
            b"{}"
        )

        # Open 2 in-flight connections that occupy all worker slots.
        s1 = socket.create_connection(("127.0.0.1", port), timeout=2.0)
        s2 = socket.create_connection(("127.0.0.1", port), timeout=2.0)
        s1.sendall(req_bytes)
        s2.sendall(req_bytes)

        # Wait until both workers are inside BlockingHandler.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with lock:
                if active_now == 2:
                    break
            time.sleep(0.01)
        assert active_now == 2

        # 3rd concurrent connection must be immediately rejected with 503.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s3:
            s3.sendall(req_bytes)
            rejected = _read_all(s3, timeout=2.0)
        assert b"503 Service Unavailable" in rejected
        assert max_observed == 2

        # Release the 2 in-flight requests and verify they complete cleanly.
        release.set()
        assert b"200" in _read_all(s1, timeout=2.0)
        assert b"200" in _read_all(s2, timeout=2.0)
        s1.close()
        s2.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_chunked_without_content_length_and_oversized_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=1.0, max_concurrent_requests=2
    ) as (_channel, port):
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"\r\n"
                b"0\r\n\r\n"
            )
            resp_411 = _read_all(sock, timeout=2.0)
        assert b"411" in resp_411

        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 999999999\r\n"
                b"\r\n"
            )
            resp_413 = _read_all(sock, timeout=2.0)
        assert b"413" in resp_413

        # Duplicate Content-Length and TE+CL smuggling frames are rejected with 400.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 2\r\n"
                b"Content-Length: 2\r\n"
                b"\r\n"
                b"{}"
            )
            resp_dup = _read_all(sock, timeout=2.0)
        assert b"400" in resp_dup

        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"Content-Length: 2\r\n"
                b"\r\n"
                b"{}"
            )
            resp_te_cl = _read_all(sock, timeout=2.0)
        assert b"400" in resp_te_cl

        # Truncated body closed early before Content-Length bytes is rejected with 400.
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 20\r\n"
                b"\r\n"
                b"{}"
            )
            sock.shutdown(socket.SHUT_WR)
            resp_trunc = _read_all(sock, timeout=2.0)
        assert b"400" in resp_trunc


def test_json_null_body_still_sends_http_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A JSON 'null' body decodes to None and must not be confused with a read error."""
    with _running_msteams_channel(
        monkeypatch, request_timeout_s=1.0, max_concurrent_requests=2
    ) as (_channel, port):
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.sendall(
                b"POST /api/messages HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Content-Length: 4\r\n"
                b"\r\n"
                b"null"
            )
            resp = _read_all(sock, timeout=2.0)
        assert b"200" in resp
