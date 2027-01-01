"""Bounded per-run progress events for the backtest tool, separate from results."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any, BinaryIO, Iterable

from backtest.engines._market_hooks import strip_local_prefix

MAX_BYTES = 64 * 1024
SYMBOL = re.compile(r"[A-Za-z0-9^][A-Za-z0-9&./=^_-]{0,31}")
ENGINE_MARKETS = {
    "ChinaAEngine": "a_share", "ChinaFuturesEngine": "futures", "GlobalFuturesEngine": "futures",
    "IndiaEquityEngine": "india_equity", "KoreaEquityEngine": "kr_equity",
    "TaiwanEquityEngine": "taiwan_equity", "VietnamEquityEngine": "vietnam_equity",
    "BrazilEquityEngine": "br_equity", "ArgentinaEquityEngine": "ar_equity",
    "CryptoEngine": "crypto", "ForexEngine": "forex", "CompositeEngine": "composite",
}
MARKETS = {*ENGINE_MARKETS.values(), "us_equity", "hk_equity", "ca_equity", "uk_equity", "options"}


def channel_path(run_dir: Path, token: str) -> Path:
    """Resolve a channel only inside the already validated run directory."""
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("Invalid progress token")
    return run_dir / f".progress-{token}.jsonl"


def requested_symbols(codes: list) -> set[str]:
    """Include the aliases used by local and crypto loaders."""
    bare = {strip_local_prefix(code) for code in codes if isinstance(code, str)}
    return bare | {code.replace("/", "-").upper() for code in bare}


class Writer:
    """Track emitted symbols and the byte budget for one runner process."""

    def __init__(self, stream: BinaryIO, codes: list[str]):
        self.symbols = requested_symbols(codes)
        self.stream = stream
        self.total = len(codes)
        self.done: set[str] = set()
        self.switched: set[str] = set()
        self.size = 0
        self.fetch_full = False

    def write(self, stage: str, **fields: object) -> None:
        """Append a complete record only while the channel has room."""
        line = (json.dumps({"stage": stage, **fields}, separators=(",", ":")) + "\n").encode()
        # Leave space for the engine selection even when a large basket exhausts the fetch budget.
        limit = MAX_BYTES if stage == "simulate" else MAX_BYTES - 96
        if self.size + len(line) > limit:
            self.fetch_full = True
            return
        try:
            self.stream.write(line)
            self.size += len(line)
        except OSError:
            self.fetch_full = True
            self.size = MAX_BYTES


_active: ContextVar[Writer | None] = ContextVar("backtest_progress", default=None)


@contextmanager
def reporting(run_dir: Path, token: str | None, codes: list[str]):
    """Scope fetch callbacks to this invocation; direct runner calls need no file."""
    stream = None
    if token:
        try:
            stream = channel_path(run_dir, token).open("xb", buffering=0)
        except (OSError, ValueError):
            pass
    writer = Writer(stream, codes) if stream else None
    previous = _active.set(writer)
    try:
        yield writer
    finally:
        _active.reset(previous)
        if stream:
            with suppress(OSError):
                stream.close()


def fetched(symbols: Iterable[str]) -> None:
    """Report each instrument after bar preparation, once per run."""
    writer = _active.get()
    if writer:
        for symbol in symbols:
            if not writer.fetch_full and symbol in writer.symbols and symbol not in writer.done:
                writer.done.add(symbol)
                writer.write("fetch", symbol=symbol, current=len(writer.done), total=writer.total)


def switching(symbols: Iterable[str], previous: str, replacement: str) -> None:
    """Report the first actual switch per symbol before calling the replacement."""
    writer = _active.get()
    if writer and previous != replacement:
        for symbol in symbols:
            if not writer.fetch_full and symbol in writer.symbols and symbol not in writer.switched:
                writer.switched.add(symbol)
                writer.write("fallback", symbol=symbol, previous=previous, replacement=replacement)


def simulating(engine: Any) -> None:
    """Name the selected execution rules, including source-dependent overrides."""
    writer = _active.get()
    if writer:
        name = type(engine).__name__
        market = ENGINE_MARKETS.get(name)
        if name == "GlobalEquityEngine":
            market = f"{engine.market}_equity"
        if market in MARKETS:
            writer.write("simulate", engine_market=market)
