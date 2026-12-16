"""File primitives of the project store: locks, atomic writes, entry files, JSONL.

Files are the source of truth. Every write to a project happens under that
project's cross-process lock (``flock`` on POSIX, ``msvcrt`` on Windows, as
``governance/ledger.py`` does), so the API, the CLI and the scheduler can
write at once without losing an edge or repeating a revision number.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.config.limits import limit_reader
from src.research_lab.provenance import evidence_json

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

_SETTINGS_PATH = Path(__file__).with_name("projects.yaml")
_held = threading.local()
_thread_locks: dict[str, threading.RLock] = {}
_thread_locks_guard = threading.Lock()


@lru_cache(maxsize=1)
def settings() -> dict[str, Any]:
    """Return the parsed ``projects.yaml``.

    Returns:
        The settings mapping.
    """
    return yaml.safe_load(_SETTINGS_PATH.read_text(encoding="utf-8")) or {}


limit = limit_reader(settings)


def _thread_lock(key: str) -> threading.RLock:
    with _thread_locks_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = _thread_locks[key] = threading.RLock()
        return lock


@contextmanager
def locked(lock_path: Path) -> Iterator[None]:
    """Hold an exclusive cross-process lock on ``lock_path``.

    Re-entrant within one thread, so a write helper may call another that
    takes the same lock. Threads of one process are serialized by an RLock
    first, because ``flock`` is per open file and a second ``open`` in the
    same thread would deadlock against itself.

    Args:
        lock_path: The lock file; created if missing.

    Yields:
        None, while the lock is held.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_path.parent.resolve() / lock_path.name)
    held: dict[str, int] = getattr(_held, "locks", None) or {}
    _held.locks = held
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    with _thread_lock(key):
        with open(lock_path, "a+b") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            elif msvcrt is not None:  # pragma: no cover - Windows
                # LK_LOCK gives up after ten one-second tries; an import or a
                # rebuild can hold the root lock longer, so wait without limit.
                handle.seek(0)
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
            held[key] = 1
            try:
                yield
            finally:
                held.pop(key, None)
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                elif msvcrt is not None:  # pragma: no cover - Windows
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` through a temporary file and ``os.replace``.

    Args:
        path: Destination.
        text: Full file content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # pragma: no cover - Windows: a reader holds the target open
            if os.name != "nt" or attempt == 39:
                raise
            time.sleep(0.05)


def render_entry(meta: dict[str, Any], body: str) -> str:
    """Render an entry file: one JSON value per frontmatter line, then the body.

    Values are JSON so nested governance, evidence lists and Unicode survive a
    round trip exactly; the body is written verbatim, because a note's
    ``content_hash`` is computed over it.

    Args:
        meta: Ordered field mapping; ``None`` values are omitted.
        body: Body text, stored byte for byte.

    Returns:
        The complete file text.
    """
    lines = [
        f"{key}: {json.dumps(value, ensure_ascii=False, sort_keys=isinstance(value, dict), allow_nan=False)}"
        for key, value in meta.items()
        if value is not None
    ]
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def parse_entry(text: str) -> tuple[dict[str, Any], str]:
    """Parse a file written by :func:`render_entry`.

    Args:
        text: File text.

    Returns:
        The metadata mapping and the verbatim body.

    Raises:
        ValueError: If the text is not an entry file.
    """
    if not text.startswith("---\n"):
        raise ValueError("entry file has no frontmatter")
    end = text.find("\n---\n", 3)
    if end < 0:
        raise ValueError("entry file frontmatter is not closed")
    meta: dict[str, Any] = {}
    for line in text[4:end].split("\n"):
        if not line.strip():
            continue
        key, sep, raw = line.partition(": ")
        if not sep:
            raise ValueError(f"malformed frontmatter line: {line[:60]!r}")
        if key in meta or key in {"content", "question", "thesis"}:
            raise ValueError("Duplicate project field. Restore the original metadata and body.")
        meta[key] = evidence_json(raw)
    return meta, text[end + 5 :]


def read_entry(path: Path) -> tuple[dict[str, Any], str]:
    """Read and parse one entry file.

    Args:
        path: Entry file.

    Returns:
        The metadata mapping and the body.
    """
    with open(path, encoding="utf-8", newline="") as handle:
        return parse_entry(handle.read())


def append_jsonl(path: Path, record: dict[str, Any], *, allow_nan: bool = False) -> None:
    """Append one JSON record as a line and fsync it.

    Callers hold the project lock, so appends never interleave. A torn last
    line left by a crash is first closed with a newline, so it cannot swallow
    the record appended after it.

    Args:
        path: JSONL file.
        record: JSON-compatible mapping.
        allow_nan: Write non-finite floats (bench metrics may be infinite, as
            SDM stored them); they read back as ``inf`` / ``nan``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=allow_nan) + "\n"
    torn = False
    if path.exists() and path.stat().st_size:
        with open(path, "rb") as tail:
            tail.seek(-1, os.SEEK_END)
            torn = tail.read(1) != b"\n"
    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write(("\n" if torn else "") + line)
        handle.flush()
        os.fsync(handle.fileno())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read every well-formed record of a JSONL file.

    A torn last line from a crash mid-append is skipped; it never held a
    committed record, since the append fsyncs before the lock is released.

    Args:
        path: JSONL file; missing means empty.

    Returns:
        Records in file order.

    Raises:
        ValueError: A record contains conflicting duplicate fields.
    """
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                value = evidence_json(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                records.append(value)
    return records
