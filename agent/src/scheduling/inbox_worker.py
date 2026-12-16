"""Process-independent, bounded local worker. Only compiled-in financial workflows run here."""

from __future__ import annotations

import importlib
import json
import pkgutil
from functools import lru_cache
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from src.config.accessor import get_env_config
from src.config.paths import get_runs_dir
from src.product.tool_policy import ToolPolicy
from src.scheduling.inbox import Event, Request, _db, _folder, ingest
from src.tools.redaction import redact_tool_result

log = logging.getLogger(__name__)

_STRATEGY = """class SignalEngine:
    def __init__(self, **kwargs):
        pass

    def generate(self, data_map):
        positions = {}
        for symbol, frame in data_map.items():
            close = frame["close"]
            positions[symbol] = (close.rolling(20).mean() > close.rolling(60).mean()).astype(float)
        return positions
"""


def _lock():
    # The OS releases this independent database lock on process death. It
    # never locks the queue and needs no writes or wall-clock expiry.
    conn = sqlite3.connect(_folder() / "worker.lock.db", timeout=0)
    try:
        conn.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as exc:
        conn.close()
        if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        return None
    return conn


def online():
    """Return whether another process owns the local execution lock."""
    if not (_folder() / "worker.lock.db").exists():
        return False
    try:
        with closing(sqlite3.connect(_folder() / "worker.lock.db", timeout=0)) as conn:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        return True
    return False


def control_worker(action):
    """Start a detached worker or request drain without signalling a stored PID.

    Args:
        action: Start or stop.

    Returns:
        Requested worker action.
    """
    if action == "start" and not online():
        kwargs = (
            {"start_new_session": True}
            if os.name != "nt"
            else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
        )
        subprocess.Popen(
            [sys.executable, "-m", "src.scheduling.inbox_worker"],
            cwd=Path(__file__).resolve().parents[2],
            env={**os.environ, "VIBE_TRADING_HOME": str(_folder().parent.resolve())},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )
    elif action == "stop":
        with _db(True) as db:
            db.execute("UPDATE control SET stopping=1")
    return action


@lru_cache(maxsize=1)
def _tool_modules():
    from src import tools

    return frozenset("src.tools." + m.name for m in pkgutil.iter_modules(tools.__path__) if not m.name.startswith("_"))


def _remote(name, binding):
    from src.config.loader import load_runtime_agent_config
    from src.tools.mcp import MCPRemoteTool, MCPServerAdapter, _make_cache_key, resolve_mcp_server_tool_name_segments
    from src.scheduling.inbox import _digest, _remote_binding
    from src.live.registry import is_live_broker

    servers = load_runtime_agent_config().mcp_servers
    server = binding["server"]
    config = servers.get(server)
    if (
        not config
        or not {"*", binding["remote"]}.intersection(config.readonly_tools)
        or is_live_broker(server, config.url)
        or _digest(_make_cache_key(server, config)) != binding["config"]
    ):
        raise ValueError("policy")
    adapter = MCPServerAdapter(
        server,
        config,
        local_server_name=resolve_mcp_server_tool_name_segments(servers.keys())[server],
        interactive_oauth=False,
    )
    for spec in adapter.discover_tools():
        if spec.local_name == name:
            tool = MCPRemoteTool(adapter, spec)
            if _remote_binding(tool) == binding:
                return tool
    raise ValueError("policy")


def _rebuild(name, spec, policy):
    from src.agent.tools import FileBoundTool, BaseTool
    from src.scheduling.inbox import _portable

    if spec.get("expires") and time.time() > spec["expires"]:
        raise ValueError("expired")
    if spec.get("implementation") == "src.tools.mcp.MCPRemoteTool":
        if policy.denies(name) or not spec.get("binding"):
            raise ValueError("policy")
        return _remote(name, spec["binding"])
    # Resolve only public modules in the installed tool package. No pickle,
    # filesystem paths, host callbacks or queue-controlled import roots.
    module, _, symbol = spec.get("implementation", "").rpartition(".")
    if module not in _tool_modules() or not symbol.isidentifier() or symbol.startswith("_"):
        raise ValueError("policy")
    cls = vars(importlib.import_module(module)).get(symbol)
    if (
        not isinstance(cls, type)
        or not issubclass(cls, BaseTool)
        or cls.__module__ != module
        or cls.name != name
        or cls.is_readonly is not True
        or policy.denies(name)
        or not cls.check_available()
    ):
        raise ValueError("policy")
    tool = cls(roots=policy.file_roots) if issubclass(cls, FileBoundTool) else cls()
    if not _portable(tool):
        raise ValueError("policy")
    return tool


def _run(row, cancel=None):
    from src.product.tool_results import _is_tool_success
    from src.product.result_artifacts import deliver_tool_result
    from src.agent.tools import ToolRegistry
    from src.tools.read_file_tool import ReadFileTool

    policy = ToolPolicy.from_config(get_env_config())
    kind = row["kind"]
    if not kind.startswith("chat_") and kind not in {"research", "backtest", "agent"}:
        raise ValueError("policy")
    chat = kind.startswith("chat_")
    study = kind in ("research", "chat_get_market_data")
    name = kind[5:] if chat else ("get_market_data" if study else "backtest")
    generic = name not in ("get_market_data", "backtest")
    if kind != "agent" and (policy.denies(name) or name == "backtest" and policy.denies("get_market_data")):
        raise ValueError("policy")
    spec = json.loads(row["payload"])
    root = get_runs_dir().resolve()
    if chat:
        args = spec["args"]
        folder = Path(args["run_dir"]).resolve()
        if folder.parent != root or not folder.is_dir():
            raise ValueError("workspace")
    else:
        if kind == "agent" and spec.get("parent"):
            spec.pop("parent")
            prior = spec.pop("prior", None)
        else:
            prior = None
        request = Request.model_validate(spec)
        folder = root / (time.strftime("%Y%m%d_%H%M%S_") + row["id"][:10])
        folder.mkdir(parents=True, exist_ok=False)
        args = {"run_dir": str(folder)}
        config = dict(
            codes=[request.symbol],
            start_date=str(request.start),
            end_date=str(request.end),
            source="yfinance",
            interval="1D",
        )
        if study:
            args.update(config, max_rows=4000)
        else:
            config.update(
                start_date=str(request.start - timedelta(days=150)),
                evaluation_start_date=str(request.start),
                initial_cash=100000,
                slippage_us=0.0005,
                engine="daily",
            )
            (folder / "code").mkdir()
            (folder / "config.json").write_text(json.dumps(config))
            (folder / "code/signal_engine.py").write_text(_STRATEGY)
    with _db(True) as db:
        db.execute("UPDATE tickets SET run_id=? WHERE id=?", (folder.name, row["id"]))
    if kind == "agent":
        from src.scheduling.inquiry import investigate

        event = None
        if row["event"]:
            with _db() as db:
                event = json.loads(db.execute("SELECT body FROM signals WHERE id=?", (row["event"],)).fetchone()[0])
        return investigate(request, folder, policy, event, ticket=row["id"], cancel=cancel, prior=prior)
    registry = ToolRegistry(policy=policy)
    if chat and spec.get("expires") and time.time() > spec["expires"]:
        raise ValueError("expired")
    if generic:
        registry.register(_rebuild(name, spec, policy))
    else:
        from src.tools.backtest_tool import BacktestTool
        from src.tools.market_data_tool import MarketDataTool

        registry.register((MarketDataTool if study else BacktestTool)(roots=policy.file_roots))
    if name != "read_file" and not policy.denies("read_file"):
        registry.register(ReadFileTool(roots=policy.file_roots))
    raw = registry.execute(name, args)
    ok = _is_tool_success(raw)
    payload = {} if generic else json.loads(raw)
    report = {}
    if ok and study:
        for symbol, info in payload.get("_summary", {}).items():
            first, last = info.get("first_close"), info.get("last_close")
            if first and last and not info.get("sampled"):
                report[symbol] = {
                    k: info.get(k) for k in ("first_time", "last_time", "first_close", "last_close", "returned_rows")
                }
                report[symbol]["return_pct"] = 100 * (last / first - 1)
        if not chat and request.symbol not in report:
            raise ValueError("missing_data")
    elif ok and not generic:
        facts = payload.get("summary") or payload.get("run_facts") or {}
        metrics = facts.get("metrics", {})
        report = {
            k: metrics[k]
            for k in ("total_return", "max_drawdown", "sharpe", "trade_count", "benchmark_return")
            if k in metrics
        }
        if not chat and "max_drawdown" not in report:
            raise ValueError("missing_data")
    if chat:
        result = raw if generic else deliver_tool_result(raw, folder, registry, tool_name=name)
        reply = _folder() / ("reply-" + row["id"] + ".json")
        with os.fdopen(os.open(reply, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
            out.write(redact_tool_result(result))
    if generic and ok:
        report = {"summary": redact_tool_result(result)[:1600]}
    if not ok:
        raise ValueError("tool_failed")
    json.dumps(report, allow_nan=False)
    return report


def _complete(row, cancel=None):
    try:
        result = _run(row, cancel)
        state, reason = "completed", row["reason"]
    except Exception as exc:
        log.exception("Research ticket %s failed", row["id"])
        result = None
        state = "failed"
        reason = (
            str(exc)
            if str(exc) in {"missing_data", "policy", "workspace", "tool_failed", "expired"}
            else "execution_error"
        )
    _save_receipt(row, state, reason, result)


def _save_receipt(row, state, reason, result):
    with _db(True) as db:
        if row["kind"] == "agent":
            from src.scheduling.inbox import _continuation

            if db.execute("SELECT state FROM tickets WHERE id=?", (row["id"],)).fetchone()[0] == "cancelling":
                state, reason, result = "cancelled", "cancel", None
            elif state == "completed":
                # Serialize the last model response with an instruction racing it.
                late = db.execute(
                    "SELECT message FROM research_inputs WHERE ticket=? AND delivered=0 ORDER BY seq", (row["id"],)
                ).fetchall()
                if late:
                    child = _continuation(db, row, late[0][0], result)
                    db.execute("UPDATE research_inputs SET delivered=1 WHERE ticket=?", (row["id"],))
                    db.executemany(
                        "INSERT INTO research_inputs(ticket,message) VALUES(?,?)", [(child, m[0]) for m in late[1:]]
                    )
        db.execute(
            "UPDATE tickets SET updated=?,state=?,reason=?,result=? WHERE id=?",
            (time.time(), state, reason, json.dumps(result, allow_nan=False), row["id"]),
        )
        _notice(db, row["id"])


def _notice(db, key):
    from src.notifications.contracts import record

    row = db.execute("SELECT kind,tries,state,reason FROM tickets WHERE id=?", (key,)).fetchone()
    if row["state"] != "cancelled" and not row["kind"].startswith("chat_"):
        record(db, "inbox", key, row["tries"], row["state"], reason=row["reason"], attempt=row["tries"])


def _emit():
    # Durable outbox: a crash between evaluation and acknowledgement can
    # redeliver the event, but (source, key) cannot create a second decision.
    with _db() as db:
        rows = db.execute(
            "SELECT * FROM tickets WHERE state='completed' AND emitted=0 AND event IS NULL LIMIT 16"
        ).fetchall()
    for row in rows:
        result = json.loads(row["result"])
        if row["kind"] in ("research", "chat_get_market_data"):
            values = [(s, "return_pct", data["return_pct"]) for s, data in result.items()]
        else:
            values = (
                [(row["symbol"], "drawdown_pct", 100 * result["max_drawdown"])]
                if result.get("max_drawdown") is not None
                else []
            )
        for symbol, topic, value in values:
            if not symbol.endswith(".US"):
                continue
            try:
                spec = json.loads(row["payload"])
                as_of = spec.get("end") or spec.get("args", {}).get("end_date")
                if not as_of or str(as_of) < "1981-01-01":
                    continue
                event = Event(
                    source="local",
                    as_of=as_of,
                    key=row["id"] + "." + symbol,
                    topic=topic,
                    symbol=symbol,
                    value=value,
                    observed=row["updated"],
                )
            except ValueError:
                continue
            with _db() as db:
                if not db.execute(
                    """SELECT 1 FROM policies WHERE enabled=1 AND json_extract(spec,'$.source')='local'
                    AND json_extract(spec,'$.topic')=? AND json_extract(spec,'$.symbol')=?""",
                    (topic, symbol),
                ).fetchone():
                    continue
            ingest(event, internal=True)
        with _db(True) as db:
            db.execute("UPDATE tickets SET emitted=1 WHERE id=?", (row["id"],))


def serve():
    """Run the independent worker, draining active jobs on a graceful stop.

    Returns:
        Exit status. A second owner exits without taking work.
    """
    lock = _lock()
    if lock is None:
        return 1
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    with (
        closing(lock),
        closing(sqlite3.connect(_folder() / "inbox.db")) as monitor,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        with _db(True) as db:
            db.execute("INSERT OR REPLACE INTO control VALUES(1,0)")
            lost = db.execute(
                "UPDATE tickets SET state='interrupted',reason='worker_lost',updated=? WHERE state='running' RETURNING id",
                (time.time(),),
            ).fetchall()
            for item in lost:
                _notice(db, item["id"])
            db.execute(
                "UPDATE tickets SET state='cancelled',reason='cancel',updated=? WHERE state='cancelling'",
                (time.time(),),
            )
        active = {}
        cancellations = {}

        while not stopped.is_set():
            version = monitor.execute("PRAGMA data_version").fetchone()[0]
            for key, future in list(active.items()):
                if future.done():
                    future.result()
                    del active[key]
                    cancellations.pop(key, None)
            _emit()
            with _db() as db:
                if db.execute("SELECT stopping FROM control").fetchone()[0]:
                    break
                for item in db.execute("SELECT id FROM tickets WHERE state='cancelling'"):
                    signal_event = cancellations.get(item[0])
                    if signal_event:
                        signal_event.set()
                pending = db.execute(
                    "SELECT * FROM tickets WHERE state='queued' ORDER BY created LIMIT ?", (2 - len(active),)
                ).fetchall()
            for row in pending:
                with _db(True) as db:
                    if stopped.is_set() or db.execute("SELECT stopping FROM control").fetchone()[0]:
                        break
                    now = time.time()
                    if not db.execute(
                        """UPDATE tickets SET state='running',started=?,updated=?,tries=tries+1
                            WHERE id=? AND state='queued'""",
                        (now, now, row["id"]),
                    ).rowcount:
                        continue
                cancellations[row["id"]] = threading.Event()
                active[row["id"]] = pool.submit(_complete, row, cancellations[row["id"]])
            # A persistent read connection detects commits without reopening
            # the queue on every short poll. Recheck periodically on idle.
            for _ in range(2 if active else 20):
                if stopped.wait(0.05) or monitor.execute("PRAGMA data_version").fetchone()[0] != version:
                    break
        for future in active.values():
            future.result()
        _emit()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
