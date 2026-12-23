"""Forward bounded runner progress on the active tool's emitter."""

from __future__ import annotations

import json
import os
import stat
import threading
import uuid
from contextlib import contextmanager, suppress
from contextvars import copy_context
from pathlib import Path

from backtest import progress
from backtest.loaders.registry import VALID_SOURCES
from src.kernel.progress import _get_emitter, _set_emitter, emit_progress


def _forward(line: bytes, symbols: set[str], total: int, seen: set[tuple[str, str]]) -> None:
    """Publish only recognized metadata for symbols in the requested basket."""
    try:
        row = json.loads(line)
    except (ValueError, UnicodeError, RecursionError):
        return
    if not isinstance(row, dict):
        return
    stage = row.get("stage")
    symbol = row.get("symbol", "")
    if not isinstance(stage, str) or not isinstance(symbol, str) or (stage, symbol) in seen:
        return
    if symbol and (symbol not in symbols or not progress.SYMBOL.fullmatch(symbol)):
        return
    if stage == "fetch":
        count = row.get("current")
        if type(count) is not int or type(row.get("total")) is not int or row["total"] != total:
            return
        if not 0 <= count <= total or bool(symbol) != bool(count):
            return
        emit_progress(stage, current=count, total=total, message=symbol,
                      detail={"symbol": symbol} if symbol else None)
    elif stage == "simulate" and not symbol:
        market = row.get("engine_market")
        if not isinstance(market, str) or market not in progress.MARKETS:
            return
        emit_progress(stage, detail={"engine_market": market})
    elif stage == "fallback" and symbol:
        previous, replacement = row.get("previous"), row.get("replacement")
        if not all(isinstance(s, str) and s in VALID_SOURCES and s != "auto" for s in (previous, replacement)):
            return
        if previous == replacement:
            return
        emit_progress(stage, message=symbol,
                      detail={"symbol": symbol, "previous": previous, "replacement": replacement})
    else:
        return
    seen.add((stage, symbol))


@contextmanager
def relay_progress(run_dir: Path, codes: object):
    """Tail this invocation until runner exit, including the final short write."""
    emitter = _get_emitter()
    if emitter is None or not isinstance(codes, list):
        yield []
        return

    token = uuid.uuid4().hex
    path = progress.channel_path(run_dir, token)
    symbols = progress.requested_symbols(codes)
    stopped = threading.Event()

    def relay() -> None:
        # Kernel progress is thread-local; this thread belongs to exactly one invocation.
        _set_emitter(emitter)
        seen: set[tuple[str, str]] = set()
        consumed = 0
        pending = b""
        stream = None
        try:
            while True:
                final = stopped.is_set()
                if stream is None:
                    try:
                        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                        flags |= getattr(os, "O_BINARY", 0)
                        stream = os.fdopen(os.open(path, flags), "rb")
                    except FileNotFoundError:
                        pass
                if stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        break
                    chunk = stream.read(progress.MAX_BYTES - consumed)
                    consumed += len(chunk)
                    lines = (pending + chunk).split(b"\n")
                    pending = lines.pop()
                    for line in lines:
                        _forward(line, symbols, len(codes), seen)
                if final or consumed == progress.MAX_BYTES:
                    break
                stopped.wait(0.1)
        except OSError:
            pass
        finally:
            if stream:
                stream.close()
            _set_emitter(None)

    thread = threading.Thread(target=copy_context().run, args=(relay,), name="backtest-progress", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        # Thread exhaustion must not prevent execution of the tool itself.
        yield []
        return
    try:
        yield [token]
    finally:
        stopped.set()
        thread.join()
        with suppress(OSError):
            path.unlink()
