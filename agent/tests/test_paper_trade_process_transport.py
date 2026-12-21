"""Private worker pipes coexist with an open, blocked MCP-like stdin."""

import io
import json
import os
import pickle
import queue
import struct
import subprocess
import sys
import threading
from pathlib import Path

import pandas as pd
import pytest

from src.paper.matching.schema import AccountState
from src.paper.matching.strategy_process import (
    MAX_FRAME_BYTES,
    StrategyConnection,
    encode_frame,
    read_frame,
    start_strategy_process,
)


def test_worker_starts_while_host_stdin_is_blocked_and_prints_do_not_corrupt_ipc():
    driver = r"""
import sys, threading
from src.paper.matching.strategy_process import start_strategy_process
blocked = threading.Thread(target=lambda: sys.stdin.buffer.read(1), daemon=True)
blocked.start()
payload = {
    "source": "print('strategy output')\nclass SignalEngine:\n    def generate_signals(self, ctx, trade_date): return []\n",
    "filename": "synthetic.py", "days": (), "symbols": (),
}
process, connection = start_strategy_process(payload)
try:
    assert connection.poll(20), 'no worker startup'
    assert connection.recv() == ('ready',)
    assert connection.poll(5)
    assert connection.recv() == ('done',)
    process.wait(timeout=5)
finally:
    if process.poll() is None:
        process.kill()
        process.wait(timeout=5)
    connection.close()
assert not connection.thread.is_alive(), 'IPC reader leaked'
print('private-ipc-ok', flush=True)
blocked.join(timeout=20)
assert not blocked.is_alive()
"""
    bootstrap = f"import sys; sys.path[:] = {sys.path!r}; exec({driver!r})"
    host = subprocess.Popen(
        [sys.executable, "-B", "-u", "-c", bootstrap],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    received = queue.Queue()
    reader = threading.Thread(
        target=lambda: received.put(host.stdout.readline()), daemon=True
    )
    reader.start()
    try:
        line = received.get(timeout=30)
        _, stderr = host.communicate(input=b"x", timeout=10)
        assert line in {b"private-ipc-ok\n", b"private-ipc-ok\r\n"}, stderr.decode(
            errors="replace"
        )
        assert host.returncode == 0, stderr.decode(errors="replace")
    finally:
        if host.poll() is None:
            host.kill()
        host.communicate(timeout=5)
        reader.join(timeout=1)


def test_raw_fd1_writes_and_fd0_reads_cannot_corrupt_strategy_ipc():
    """Strategy writes to OS fd 1 and reads from fd 0 stay isolated from parent IPC."""
    fake_json_frame = encode_frame(("error", "2026-02-05", "InjectedFromFd1"))
    fake_pickle_bytes = pickle.dumps(("ready", "from-pickle"))
    source = (
        "import os\n"
        f"os.write(1, {fake_json_frame!r})\n"
        f"os.write(1, {fake_pickle_bytes!r})\n"
        "os.write(1, b'raw-c-level-stdout-noise\\n')\n"
        "assert os.read(0, 1) == b'', 'fd 0 must not expose parent IPC'\n"
        "class SignalEngine:\n"
        "    def generate_signals(self, ctx, trade_date):\n"
        f"        os.write(1, {fake_json_frame!r})\n"
        "        assert os.read(0, 1) == b''\n"
        "        return [{'symbol': 'AAPL', 'side': 'buy', 'qty': 1, 'reason': 'fd-isolated'}]\n"
    )
    payload = {
        "source": source,
        "filename": "fd_isolation_probe.py",
        "days": ("2026-02-05",),
        "symbols": ("AAPL",),
    }
    frame = pd.DataFrame(
        [[100.0, 101.0, 99.0, 100.5, 1000.0]],
        index=pd.DatetimeIndex(["2026-02-04"], name="trade_date"),
        columns=["open", "high", "low", "close", "volume"],
    )
    process, connection = start_strategy_process(payload)
    try:
        assert connection.poll(20), "worker did not reach ready state"
        assert connection.recv() == ("ready",)
        connection.send((AccountState(cash=10000.0, positions=()), {"AAPL": frame}))
        assert connection.poll(20), "worker did not reply for day"
        assert connection.recv() == (
            "day",
            "2026-02-05",
            [
                {
                    "symbol": "AAPL",
                    "side": "buy",
                    "qty": 1.0,
                    "limit": None,
                    "reason": "fd-isolated",
                }
            ],
        )
        assert connection.poll(5)
        assert connection.recv() == ("done",)
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        connection.close()
    assert not connection.thread.is_alive()


class _PickleSideEffect:
    called = False

    def __reduce__(self):
        return (_record_pickle_exec, ())


def _record_pickle_exec():
    _PickleSideEffect.called = True
    return "executed"


def _raw_json_frame(payload: object) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    return struct.pack("!I", len(body)) + body


@pytest.mark.parametrize(
    "raw_bytes",
    [
        pickle.dumps(_PickleSideEffect()),
        struct.pack("!I", len(pickle.dumps(_PickleSideEffect())))
        + pickle.dumps(_PickleSideEffect()),
        struct.pack("!I", 4) + b"\xff\xfe\xfd\xfc",
        struct.pack("!I", 9) + b"not-json!",
        struct.pack("!I", 3) + b"NaN",
        struct.pack("!I", 8) + b"Infinity",
        struct.pack("!I", 9) + b"-Infinity",
        struct.pack("!I", 0),
        struct.pack("!I", MAX_FRAME_BYTES + 1) + b"{}",
        struct.pack("!I", 10) + b"short",
        _raw_json_frame(123),
        _raw_json_frame({"__ipc__": "account_state", "cash": 0, "positions": []}),
        _raw_json_frame(["error", "2026-02-05", "Bad\nIdentifier"]),
        _raw_json_frame(["day", "2026-02-05", "not-a-list"]),
    ],
    ids=[
        "raw_pickle",
        "framed_pickle",
        "invalid_utf8",
        "invalid_json",
        "json_nan",
        "json_inf",
        "json_neginf",
        "zero_length",
        "oversized_header",
        "truncated_body",
        "non_array_json",
        "domain_tag_from_child",
        "invalid_error_identifier",
        "non_list_orders",
    ],
)
def test_non_json_and_malformed_frames_fail_closed(raw_bytes):
    """Non-JSON, pickle, non-finite, oversized, and illegal child frames fail closed."""
    _PickleSideEffect.called = False
    with pytest.raises((ValueError, EOFError, UnicodeDecodeError)):
        read_frame(io.BytesIO(raw_bytes))
    assert not _PickleSideEffect.called

    conn = StrategyConnection(io.BytesIO(raw_bytes), io.BytesIO(), background=True)
    try:
        assert conn.poll(5)
        with pytest.raises(EOFError):
            conn.recv()
    finally:
        conn.close()
    assert not _PickleSideEffect.called
    assert not conn.thread.is_alive()


def test_strategy_worker_uses_cleaned_env_private_home_and_cleans_tempdir(monkeypatch):
    """Worker inherits no parent secrets and cleans up its ephemeral sandbox dir."""
    monkeypatch.setenv("PAPER_MATCH_TEST_SECRET", "parent-only-secret")
    parent_home = str(Path.home().resolve())
    source = (
        "import os\n"
        "from pathlib import Path\n"
        "class SignalEngine:\n"
        "    def generate_signals(self, ctx, trade_date):\n"
        "        assert os.environ.get('PAPER_MATCH_TEST_SECRET') is None\n"
        "        home = Path(os.environ['HOME']).resolve()\n"
        "        tmp = Path(os.environ.get('TMPDIR') or os.environ['TEMP']).resolve()\n"
        "        cwd = Path(os.getcwd()).resolve()\n"
        f"        assert str(home) != {parent_home!r}\n"
        "        assert tmp == home == cwd\n"
        "        return [{'symbol': 'AAPL', 'side': 'buy', 'qty': 1, 'reason': str(home)}]\n"
    )
    payload = {
        "source": source,
        "filename": "env_isolation_probe.py",
        "days": ("2026-02-05",),
        "symbols": ("AAPL",),
    }
    process, connection = start_strategy_process(payload)
    private_dir: Path | None = None
    try:
        assert connection.poll(20)
        assert connection.recv() == ("ready",)
        connection.send((AccountState(cash=10000.0, positions=()), {}))
        assert connection.poll(20)
        reply = connection.recv()
        assert reply[0] == "day" and reply[1] == "2026-02-05", reply
        private_dir = Path(reply[2][0]["reason"])
        assert private_dir.exists()
        assert connection.poll(5)
        assert connection.recv() == ("done",)
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        connection.close()
    assert private_dir is not None
    assert not private_dir.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt profile check")
def test_invalid_seatbelt_profile_fails_closed(monkeypatch):
    """A malformed Seatbelt profile must fail closed, never silently spawn unsandboxed."""
    import src.paper.sandbox as sandbox

    if not os.path.isfile(sandbox._SEATBELT):
        pytest.skip("sandbox-exec unavailable")
    monkeypatch.setattr(sandbox, "_seatbelt", lambda *args: "(invalid-profile)")
    payload = {
        "source": "class SignalEngine:\n    def generate_signals(self, ctx, trade_date): return []\n",
        "filename": "seatbelt_fail_closed.py",
        "days": (),
        "symbols": (),
    }
    with pytest.raises(OSError, match="Seatbelt"):
        start_strategy_process(payload)
