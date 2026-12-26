"""Private strategy IPC using length-prefixed JSON over isolated OS pipes.

Replaces pickle with strict length-prefixed UTF-8 JSON, moves the IPC pipes
off OS file descriptors 0/1, enforces a closed child-reply contract at the
parent boundary, and reuses ``src.paper.sandbox`` OS isolation layers without
altering strategy execution business logic.
"""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import signal
import site
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

_HEADER = struct.Struct("!I")
MAX_FRAME_BYTES = 64 * 1024 * 1024
_IPC_TAG = "__ipc__"
_AGENT = Path(__file__).resolve().parents[3]


def _reject_json_constant(token: str) -> Any:
    raise ValueError(
        f"Non-standard JSON constant not allowed on strategy IPC: {token!r}"
    )


def _read_exact(stream: Any, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("strategy process closed its protocol")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _encode_cell(value: Any) -> float | str | None:
    number = float(value)
    if math.isnan(number):
        return None
    if math.isinf(number):
        return "+inf" if number > 0 else "-inf"
    return number


def _decode_cell(value: Any) -> float:
    if value is None:
        return float("nan")
    if value == "+inf":
        return float("inf")
    if value == "-inf":
        return float("-inf")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Expected numeric bar cell, got {type(value).__name__}")
    return float(value)


def _encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float not allowed on strategy IPC: {value!r}")
        return value
    if isinstance(value, (list, tuple)):
        return [_encode_value(item) for item in value]
    if isinstance(value, dict):
        if _IPC_TAG in value:
            raise ValueError(f"Reserved IPC key not allowed: {_IPC_TAG!r}")
        return {str(key): _encode_value(item) for key, item in value.items()}
    cls_name = type(value).__name__
    if (
        cls_name == "AccountState"
        and hasattr(value, "cash")
        and hasattr(value, "positions")
    ):
        return {
            _IPC_TAG: "account_state",
            "cash": float(value.cash),
            "positions": [
                [pos.symbol, float(pos.qty), float(pos.avg_cost)]
                for pos in value.positions
            ],
        }
    if (
        cls_name == "DataFrame"
        and hasattr(value, "columns")
        and hasattr(value, "index")
    ):
        return {
            _IPC_TAG: "dataframe",
            "columns": [str(col) for col in value.columns],
            "index": [ts.isoformat() for ts in value.index],
            "index_name": value.index.name,
            "rows": [
                [_encode_cell(cell) for cell in row]
                for row in value.itertuples(index=False, name=None)
            ],
        }
    raise TypeError(f"Unsupported type on strategy IPC: {cls_name}")


def _decode_domain_object(raw: dict[str, Any]) -> Any:
    kind = raw.get(_IPC_TAG)
    if kind == "account_state":
        from .schema import AccountState, Position

        positions = tuple(
            Position(symbol=str(sym), qty=float(qty), avg_cost=float(avg_cost))
            for sym, qty, avg_cost in raw["positions"]
        )
        return AccountState(cash=float(raw["cash"]), positions=positions)
    if kind == "dataframe":
        import pandas as pd

        columns = list(raw["columns"])
        index_name = raw.get("index_name")
        if not raw["rows"]:
            empty_cols = {col: pd.Series(dtype="float64") for col in columns}
            return pd.DataFrame(empty_cols, index=pd.DatetimeIndex([], name=index_name))
        rows = [[_decode_cell(cell) for cell in row] for row in raw["rows"]]
        index = pd.DatetimeIndex(pd.to_datetime(raw["index"]), name=index_name)
        return pd.DataFrame(rows, index=index, columns=columns, dtype="float64")
    raise ValueError(f"Unknown IPC object tag: {kind!r}")


def _decode_value(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if isinstance(value, dict):
        if _IPC_TAG in value:
            return _decode_domain_object(value)
        return {key: _decode_value(item) for key, item in value.items()}
    return value


def _validate_child_message(value: Any) -> tuple[Any, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError("Strategy child message must be a non-empty JSON array")
    tag = value[0]
    if tag in ("ready", "done") and len(value) == 1:
        return (tag,)
    if (
        tag == "error"
        and len(value) == 3
        and isinstance(value[1], str)
        and isinstance(value[2], str)
        and value[2].isidentifier()
        and len(value[2]) <= 128
    ):
        return (tag, value[1], value[2])
    if (
        tag == "day"
        and len(value) == 3
        and isinstance(value[1], str)
        and isinstance(value[2], list)
    ):
        return (tag, value[1], value[2])
    raise ValueError(f"Invalid strategy child IPC message: {tag!r}")


def encode_frame(message: Any) -> bytes:
    """Encode a message into a length-prefixed strict UTF-8 JSON frame."""
    body = json.dumps(
        _encode_value(message), allow_nan=False, separators=(",", ":")
    ).encode("utf-8")
    if not body or len(body) > MAX_FRAME_BYTES:
        raise ValueError(f"Strategy IPC frame size out of bounds: {len(body)} bytes")
    return _HEADER.pack(len(body)) + body


def read_frame(
    stream: Any, *, allow_domain_types: bool = False, max_bytes: int = MAX_FRAME_BYTES
) -> Any:
    """Read and strictly decode one length-prefixed UTF-8 JSON frame."""
    (length,) = _HEADER.unpack(_read_exact(stream, _HEADER.size))
    if length <= 0 or length > max_bytes:
        raise ValueError(f"Strategy IPC frame length out of bounds: {length}")
    raw = _read_exact(stream, length).decode("utf-8")
    value = json.loads(raw, parse_constant=_reject_json_constant)
    if not allow_domain_types:
        return _validate_child_message(value)
    decoded = _decode_value(value)
    return tuple(decoded) if isinstance(decoded, list) else decoded


class StrategyConnection:
    """Connection-compatible JSON messages with a bounded parent-side poll."""

    def __init__(
        self,
        reader: Any,
        writer: Any,
        *,
        background: bool = False,
        allow_domain_types: bool = False,
        on_close: Callable[[], None] | None = None,
    ):
        self.reader = reader
        self.writer = writer
        self._allow_domain_types = allow_domain_types
        self._on_close = on_close
        self._closed = False
        self.messages: queue.Queue = queue.Queue()
        self.pending = None
        self.thread = None
        if background:
            self.thread = threading.Thread(
                target=self._read, name="paper-strategy-ipc", daemon=True
            )
            self.thread.start()

    def _read(self) -> None:
        try:
            while True:
                self.messages.put(
                    (
                        True,
                        read_frame(
                            self.reader, allow_domain_types=self._allow_domain_types
                        ),
                    )
                )
        except Exception:
            self.messages.put((False, None))

    def send(self, message: Any) -> None:
        self.writer.write(encode_frame(message))
        self.writer.flush()

    def poll(self, timeout: float) -> bool:
        if self.pending is None:
            try:
                self.pending = self.messages.get(timeout=timeout)
            except queue.Empty:
                return False
        return True

    def recv(self) -> Any:
        if self.thread is None:
            return read_frame(self.reader, allow_domain_types=self._allow_domain_types)
        success, message = (
            self.pending if self.pending is not None else self.messages.get()
        )
        self.pending = None
        if not success:
            raise EOFError("strategy process closed its protocol")
        return message

    def close(self) -> None:
        # Caller reaps the child first, releasing any blocked pipe read.
        if self.thread is not None:
            self.thread.join(timeout=1.0)
        for stream in (self.writer, self.reader):
            try:
                stream.close()
            except OSError:
                pass
        if not self._closed:
            self._closed = True
            if self._on_close is not None:
                try:
                    self._on_close()
                except OSError:
                    pass


def _isolate_protocol_fds() -> tuple[int, int]:
    """Move IPC pipes off OS fds 0/1 and neutralize stdin/stdout."""
    proto_read_fd = os.dup(0)
    proto_write_fd = os.dup(1)
    if os.name == "nt":
        import msvcrt

        msvcrt.setmode(proto_read_fd, os.O_BINARY)
        msvcrt.setmode(proto_write_fd, os.O_BINARY)
    devnull_fd = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(devnull_fd, 0)
    finally:
        os.close(devnull_fd)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return proto_read_fd, proto_write_fd


def _apply_rlimits(as_bytes: int, nofile: int) -> None:
    try:
        import resource
    except ImportError:
        return
    for limit, target in (
        (resource.RLIMIT_AS, as_bytes),
        (resource.RLIMIT_NOFILE, nofile),
    ):
        try:
            soft, hard = resource.getrlimit(limit)
            new_hard = target if hard == resource.RLIM_INFINITY else min(target, hard)
            resource.setrlimit(limit, (min(target, new_hard), new_hard))
        except (ValueError, OSError):
            pass


def _interpreter_paths(
    env: dict[str, str]
) -> tuple[str, str, list[str], str | None, str | None]:
    command = os.path.abspath(sys.executable)
    exe = Path(command)
    prefixes = {sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix}
    venv_cfg = [
        p / "pyvenv.cfg"
        for p in (exe.parent, exe.parent.parent)
        if (p / "pyvenv.cfg").is_file()
    ]
    prefixes.update(str(p.parent) for p in venv_cfg)
    no_user_site = bool(sys.flags.no_user_site or env.get("PYTHONNOUSERSITE"))
    user_base = None if no_user_site else site.getuserbase()
    user_site = site.getusersitepackages() if user_base else None
    paths = [
        sys.base_prefix,
        sys.base_exec_prefix,
        *map(str, venv_cfg),
        *site.getsitepackages(sorted(prefixes)),
    ]
    return command, str(exe.resolve()), paths, user_base, user_site


def _prepare_sandbox(
    env: dict[str, str], private: Path, witness: Path
) -> tuple[list[str], str, dict[str, Any], str]:
    from src.paper.sandbox import _PYTHON, _SEATBELT, _SYSTEM_READ, _seatbelt

    command, executable, paths, user_base, user_site = _interpreter_paths(env)
    env.update(HOME=str(private), TMPDIR=str(private))
    if user_base:
        env["PYTHONUSERBASE"] = user_base
    if os.name == "nt":
        env.update(USERPROFILE=str(private), TMP=str(private), TEMP=str(private))

    extra_read = (
        tuple(
            path
            for path in (
                "/opt/homebrew/lib",
                "/opt/homebrew/opt",
                "/opt/homebrew/Cellar",
                "/usr/local/lib",
                "/usr/local/opt",
                "/usr/local/Cellar",
            )
            if os.path.exists(path)
        )
        if sys.platform == "darwin"
        else ()
    )
    read = {
        _AGENT / "src",
        _AGENT / "backtest",
        *(
            Path(path).resolve()
            for path in (*_SYSTEM_READ.get(sys.platform, ()), *paths, *extra_read)
        ),
        *(Path(path) for path in extra_read),
    }
    if user_site:
        read.add(Path(user_site).resolve())
    spec = {
        "agent": str(_AGENT),
        "read": sorted(map(str, read)),
        "write": [str(private)],
        "witness": str(witness),
    }

    sandbox_prefix: list[str] = []
    backend = "linux" if sys.platform == "linux" else "none"
    if sys.platform == "darwin" and os.path.isfile(_SEATBELT):
        prefix = [_SEATBELT, "-p", _seatbelt(spec, command, executable)]
        probe = subprocess.run(
            [*prefix, command, *_PYTHON, "-c", "pass"],
            cwd=private,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
            timeout=15.0,
        )
        if probe.returncode == 0:
            sandbox_prefix, backend = prefix, "seatbelt"
        elif probe.returncode == 71 and b"sandbox_apply: Operation not permitted" in (
            probe.stderr or b""
        ):
            logger.warning(
                "macOS Seatbelt unavailable inside an already-sandboxed parent; "
                "running strategy worker with fd, env and rlimit isolation"
            )
        else:
            raise OSError(
                f"macOS Seatbelt sandbox probe failed with exit code {probe.returncode}"
            )
    return sandbox_prefix, backend, spec, command


def start_strategy_process(payload: dict[str, Any]):
    """Start an isolated interpreter and deliver the validated source snapshot.

    Args:
        payload: Source, filename, days and universe already checked by caller.

    Returns:
        The child process and its private bidirectional JSON message connection.
    """
    from backtest.strategy_replay import CHILD_ENV
    from src.core.runner import _SANDBOX_RLIMIT_NOFILE, _rlimit_as_bytes
    from src.paper.sandbox import _PYTHON, _environment

    env = _environment() | CHILD_ENV
    state_dir = tempfile.TemporaryDirectory(prefix="vibe-paper-match-")
    try:
        root = Path(state_dir.name).resolve()
        private = root / "private"
        private.mkdir(mode=0o700)
        witness = root / "witness"
        witness.write_bytes(b"paper sandbox probe")
        witness.chmod(0o600)

        sandbox_prefix, backend, spec, command = _prepare_sandbox(env, private, witness)
        bootstrap = (
            f"import sys; sys.path.insert(0, {str(_AGENT)!r}); "
            "from src.paper.matching.strategy_process import worker_main; worker_main()"
        )
        argv = [
            *sandbox_prefix,
            command,
            *_PYTHON,
            "-c",
            bootstrap,
            backend,
            json.dumps(spec),
            str(_rlimit_as_bytes()),
            str(_SANDBOX_RLIMIT_NOFILE),
        ]
        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if os.name == "nt"
            else 0
        )
        process = subprocess.Popen(
            argv,
            cwd=private,
            env=env,
            start_new_session=(os.name == "posix"),
            creationflags=flags,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except BaseException:
        state_dir.cleanup()
        raise

    def _cleanup() -> None:
        if os.name == "posix" and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        state_dir.cleanup()

    connection = StrategyConnection(
        process.stdout, process.stdin, background=True, on_close=_cleanup
    )
    try:
        connection.send(payload)
    except BaseException:
        process.kill()
        process.wait()
        connection.close()
        raise
    return process, connection


def worker_main() -> None:
    """Isolate OS fds 0/1, apply native sandbox/rlimits, then serve JSON IPC."""
    proto_read_fd, proto_write_fd = _isolate_protocol_fds()
    if len(sys.argv) == 5:
        backend, raw_spec, as_bytes, nofile = sys.argv[1:5]
        spec = json.loads(raw_spec)
        _apply_rlimits(int(as_bytes), int(nofile))
        if backend == "linux":
            from src.paper.sandbox._linux import _install

            _install(spec)
        site.main()
        if spec["agent"] not in sys.path:
            sys.path.insert(0, spec["agent"])
    connection = StrategyConnection(
        os.fdopen(proto_read_fd, "rb"),
        os.fdopen(proto_write_fd, "wb"),
        allow_domain_types=True,
    )
    try:
        payload = connection.recv()
        from .strategy_exec import _child_main

        _child_main(connection, payload)
    finally:
        connection.close()
