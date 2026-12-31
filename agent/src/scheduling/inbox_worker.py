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
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack, closing
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from src.config.accessor import get_env_config
from src.config.paths import get_runs_dir
from src.product.tool_policy import ToolPolicy
from src.research_lab.provenance import evidence_json
from src.scheduling.inbox import (
    PORTFOLIO_TOPICS, Event, Request, WeightRevoked, _check_weight_ticket, _checked_effects,
    _checked_result, _db, _folder, _investigation_files, _result_digest, _ticket_payload,
    _weight_lineage, _weight_rule, ingest,
)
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


def _is_weight(event):
    return event and event["source"] == "local" and event["topic"] in PORTFOLIO_TOPICS


def _require_claim(db, row):
    """Reject changes to the immutable inputs captured by a portfolio worker."""
    current = db.execute("SELECT payload,rule,event FROM tickets WHERE id=?", (row["id"],)).fetchone()
    if not current or any(current[k] != row[k] for k in ("payload", "rule", "event")):
        raise WeightRevoked


def _load_event(row, spec):
    """Separate the private breakdown from the request without changing the shared signal."""
    if "portfolio_consent" in spec and (not row["event"] or not row["rule"]):
        raise WeightRevoked
    if not row["event"] and not row["rule"]:
        return None
    with _db() as db:
        db.execute("BEGIN")
        policy = _weight_rule(db, row["rule"])
        signal = db.execute("SELECT body FROM signals WHERE id=?", (row["event"],)).fetchone()
        if "portfolio_consent" in spec and not policy:
            raise WeightRevoked
        if policy:
            spec.pop("portfolio_consent", None)
            _require_claim(db, row)
            if not signal:
                raise WeightRevoked
    if not signal:
        raise ValueError("missing_data")
    try:
        event = evidence_json(signal["body"])
        if policy:
            event = Event.model_validate(event).model_dump(mode="json")
            if not _is_weight(event):
                raise WeightRevoked
        if _is_weight(event) and "weight_effects" in spec:
            event["weight_effects"] = _checked_effects(spec.pop("weight_effects"), event["value"])
    except (KeyError, TypeError, ValueError) as exc:
        if policy:
            raise WeightRevoked from exc
        raise
    return event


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
    with _db() as db:
        spec = _ticket_payload(db, row["id"], row)
    root = get_runs_dir().resolve()
    if chat:
        args = spec["args"]
        folder = Path(args["run_dir"]).resolve()
        if folder.parent != root or not folder.is_dir():
            raise ValueError("workspace")
    else:
        if kind == "agent" and spec.get("parent"):
            spec.pop("parent")
            spec.pop("parent_receipt_sha256", None)
            prior = spec.pop("prior", None)
        else:
            prior = None
        event = _load_event(row, spec)
        if _is_weight(event):
            _check_weight_ticket(row["id"], event)
        request = Request.model_validate(spec, context=event)
        folder = root / (time.strftime("%Y%m%d_%H%M%S_") + row["id"][:10])
        try:
            folder.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            # A retry can start in the same second. Never reuse the first
            # attempt's files, even when the earlier attempt was interrupted.
            folder = folder.with_name(f"{folder.name}_{uuid4().hex}")
            folder.mkdir(exist_ok=False)
        args = {"run_dir": str(folder)}
        config = dict(
            codes=[request.symbol],
            start_date=str(request.start),
            end_date=str(request.end),
            source=request.price_source,
            interval="1D",
        )
        if study:
            args.update(config, max_rows=4000)
        else:
            config.update(
                start_date=str(request.start - timedelta(days=150)),
                evaluation_start_date=str(request.start),
                initial_cash=100000,
                **({"slippage_us": 0.0005} if request.symbol.endswith(".US") else {}),
                engine="daily",
            )
            (folder / "code").mkdir()
            (folder / "config.json").write_text(json.dumps(config))
            (folder / "code/signal_engine.py").write_text(_STRATEGY)
    with _db(True) as db:
        db.execute("UPDATE tickets SET run_id=? WHERE id=?", (folder.name, row["id"]))
    if kind == "agent":
        from src.scheduling.inquiry import investigate

        return investigate(request, folder, policy, event, ticket=row["id"], cancel=cancel, prior=prior)
    registry = ToolRegistry(policy=policy)
    if chat and spec.get("expires") and time.time() > spec["expires"]:
        raise ValueError("expired")
    if generic:
        registry.register(_rebuild(name, spec, policy))
    else:
        from src.tools.backtest_tool import BacktestTool
        from src.tools.market_data_tool import MarketDataTool

        reader = (MarketDataTool if study else BacktestTool)(roots=policy.file_roots)
        if study and not chat:
            reader.research_window = request.daily_window
        registry.register(reader)
    if name != "read_file" and not policy.denies("read_file"):
        registry.register(ReadFileTool(roots=policy.file_roots))
    weight_event = not chat and _is_weight(event)
    if weight_event:
        _check_weight_ticket(row["id"], event)
    raw = registry.execute(name, args)
    if weight_event:
        _check_weight_ticket(row["id"], event)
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
    checked_body = None
    with ExitStack() as scope:
        try:
            result = _run(row, cancel)
            if row["event"]:
                event = _load_event(row, json.loads(row["payload"]))
                if _is_weight(event):
                    from src.portfolio.config import PortfolioSettingsStore

                    # Same lock order as refresh: account edits, then inbox write.
                    # Hold through the receipt AND any late follow-up, never over I/O
                    # to a model, broker or market data provider.
                    scope.enter_context(PortfolioSettingsStore().connection_store._locked())
                    checked_body = _check_weight_ticket(row["id"], event)
            state, reason = "completed", row["reason"]
        except WeightRevoked:
            state, reason, result = "cancelled", "weight_revoked", None
        except Exception as exc:
            log.exception("Research ticket %s failed", row["id"])
            result = None
            state = "failed"
            reason = (
                str(exc)
                if str(exc) in {"missing_data", "model_truncated", "tool_call_as_text", "policy", "workspace", "tool_failed", "expired"}
                else "execution_error"
            )
        _save_receipt(row, state, reason, result, checked_body)


def _notice(db, key):
    from src.notifications.contracts import record

    row = db.execute("SELECT kind,tries,state,reason FROM tickets WHERE id=?", (key,)).fetchone()
    if row["state"] != "cancelled" and not row["kind"].startswith("chat_"):
        record(db, "inbox", key, row["tries"], row["state"], reason=row["reason"], attempt=row["tries"])


def _save_receipt(row, state, reason, result, checked_body=None):
    with _db(True) as db:
        if db.execute("SELECT state FROM tickets WHERE id=?", (row["id"],)).fetchone()[0] == "cancelling":
            state, reason, result = "cancelled", "cancel", None
        elif state == "completed" and row["rule"] and (
            (policy := _weight_rule(db, row["rule"])) or "portfolio_consent" in json.loads(row["payload"])
        ):
            # Serialize the last ancestry check with the result and any late
            # continuation. Do not acquire the connection lock inside this write.
            try:
                if not policy or not policy["enabled"]:
                    raise WeightRevoked
                _require_claim(db, row)
                signal = db.execute("SELECT body FROM signals WHERE id=?", (row["event"],)).fetchone()
                if not checked_body or not signal or signal["body"] != checked_body:
                    raise WeightRevoked
                _weight_lineage(db, row["id"], row)
                if row["kind"] == "agent" and _investigation_files(row["id"], result) not in (None, "matches"):
                    raise WeightRevoked
            except WeightRevoked:
                state, reason, result = "cancelled", "weight_revoked", None
        # Persist the exact receipt before pinning it in a late follow-up.
        # Both changes commit together, including delivery of queued input.
        raw = json.dumps(result, allow_nan=False)
        db.execute(
            "UPDATE tickets SET updated=?,state=?,reason=?,result=? WHERE id=?",
            (time.time(), state, reason, raw, row["id"]),
        )
        if state == "completed":
            db.execute("INSERT INTO completed_results(ticket,digest) VALUES(?,?)",
                       (row["id"], _result_digest(row["id"], row, raw)))
            db.execute("DELETE FROM legacy_completed_results WHERE ticket=?", (row["id"],))
        _notice(db, row["id"])
        if row["kind"] == "agent" and state == "completed":
            from src.scheduling.inbox import _continuation

            # Serialize the last model response with an instruction racing it.
            late = db.execute(
                "SELECT message FROM research_inputs WHERE ticket=? AND delivered=0 ORDER BY seq", (row["id"],)
            ).fetchall()
            if late:
                child = _continuation(db, row, late[0][0])
                db.execute("UPDATE research_inputs SET delivered=1 WHERE ticket=?", (row["id"],))
                db.executemany(
                    "INSERT INTO research_inputs(ticket,message) VALUES(?,?)", [(child, m[0]) for m in late[1:]]
                )


def _emit():
    # Durable outbox: a crash between evaluation and acknowledgement can
    # redeliver the event, but (source, key) cannot create a second decision.
    with _db() as db:
        rows = db.execute(
            "SELECT * FROM tickets WHERE state='completed' AND emitted=0 AND event IS NULL LIMIT 16"
        ).fetchall()
    for row in rows:
        try:
            with _db() as db:
                result = _checked_result(db, row["id"], row, completed_agent=row["kind"] == "agent")
            if row["kind"] in ("research", "chat_get_market_data"):
                values = [(s, "return_pct", data["return_pct"]) for s, data in result.items()]
            else:
                drawdown = result.get("max_drawdown")
                if drawdown is not None and type(drawdown) not in (int, float):
                    raise ValueError
                values = [(row["symbol"], "drawdown_pct", 100 * drawdown)] if drawdown is not None else []
        except (ValueError, TypeError, KeyError, AttributeError):
            # Quarantine this event without starving later batches or changing the original receipt.
            with _db(True) as db:
                db.execute("UPDATE tickets SET emitted=-1 WHERE id=? AND emitted=0 AND result IS ?",
                           (row["id"], row["result"]))
            continue
        for symbol, topic, value in values:
            if not symbol.endswith(".US"):
                continue
            try:
                spec = evidence_json(row["payload"])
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
    from src.scheduling.close_alerts import due_symbol, check_due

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
                "UPDATE tickets SET state='cancelled',reason='cancel',result=NULL,updated=? WHERE state='cancelling'",
                (time.time(),),
            )
        active = {}
        cancellations = {}

        while True:
            version = monitor.execute("PRAGMA data_version").fetchone()[0]
            for key, future in list(active.items()):
                if future.done():
                    if key is None:
                        try:
                            future.result()
                        except Exception:
                            log.exception("Daily alert check failed")
                    else:
                        future.result()
                    del active[key]
                    cancellations.pop(key, None)
            _emit()
            with _db() as db:
                if db.execute("SELECT stopping FROM control").fetchone()[0]:
                    stopped.set()
                for item in db.execute("SELECT id FROM tickets WHERE state='cancelling'"):
                    signal_event = cancellations.get(item[0])
                    if signal_event:
                        signal_event.set()
                # A close check uses one existing slot. No separate service or per-rule timer.
                check = None if stopped.is_set() or None in active or len(active) >= 2 else due_symbol(db)
                pending = [] if stopped.is_set() else db.execute(
                    "SELECT * FROM tickets WHERE state='queued' ORDER BY created LIMIT ?", (2 - len(active) - int(check is not None),)
                ).fetchall()
            if stopped.is_set():
                # Drain without claiming more work. Continue forwarding cancellations
                # even when the stop event itself is already set.
                if not active:
                    break
                wait(active.values(), timeout=0.1)
                continue
            if check is not None:
                active[None] = pool.submit(check_due, check)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
