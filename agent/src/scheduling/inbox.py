"""Durable financial research requests, event subscriptions and decision receipts."""

from __future__ import annotations

import json
from functools import lru_cache
import time
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.config.paths import get_runtime_root
from src.notifications.contracts import SCHEMA as NOTICE_SCHEMA, record
from src.scheduling._queue_db import open_queue

_SCHEMA = NOTICE_SCHEMA + """
CREATE TABLE IF NOT EXISTS research_inputs(
 seq INTEGER PRIMARY KEY, ticket TEXT NOT NULL, message TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS pending_inputs ON research_inputs(ticket,delivered,seq);
CREATE TABLE IF NOT EXISTS tickets(
 id TEXT PRIMARY KEY, created REAL, updated REAL, state TEXT, reason TEXT,
 kind TEXT, symbol TEXT, payload TEXT, result TEXT, run_id TEXT,
 session TEXT, attempt TEXT, event TEXT, rule TEXT, started REAL, tries INTEGER DEFAULT 0, emitted INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS queue ON tickets(state,created);
CREATE INDEX IF NOT EXISTS linked ON tickets(session,attempt,kind) WHERE session IS NOT NULL;
CREATE INDEX IF NOT EXISTS timeline ON tickets(updated DESC,id);
CREATE INDEX IF NOT EXISTS event_lookup ON tickets(event);
CREATE INDEX IF NOT EXISTS outbox ON tickets(emitted) WHERE state='completed' AND emitted=0 AND event IS NULL;
CREATE INDEX IF NOT EXISTS budgets ON tickets(rule,created);
CREATE TABLE IF NOT EXISTS policies(id TEXT PRIMARY KEY, spec TEXT UNIQUE, enabled INTEGER);
CREATE INDEX IF NOT EXISTS subscriptions ON policies(json_extract(spec,'$.source'),json_extract(spec,'$.topic'),json_extract(spec,'$.symbol')) WHERE enabled=1;
CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, body TEXT, received REAL);
CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY, stopping INTEGER);
"""
Token = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,96}$")
Symbol = Field(pattern=r"^[A-Z][A-Z0-9-]{0,12}\.US$")


class Request(BaseModel):
    """A fixed data workflow. No external instructions or executable paths."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    symbol: str = Symbol
    kind: Literal["research", "backtest", "agent"]
    objective: str = Field(default="", max_length=1200)
    start: date
    end: date

    @model_validator(mode="after")
    def _dates(self):
        if self.kind == "agent" and not self.objective.strip():
            raise ValueError("missing_objective")
        if not (date(1970, 1, 1) <= self.start < self.end <= date.today()) or (self.end - self.start).days > 3660:
            raise ValueError("Choose ordered historical dates within ten years")
        return self


class Rule(BaseModel):
    """One exact subscription, with a per-rule rolling budget."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    symbol: str = Symbol
    topic: str = Token
    source: str = Token
    operator: Literal["gte", "lte", "abs_gte"] = "abs_gte"
    threshold: float
    kind: Literal["research", "backtest", "agent"]
    objective: str = Field(default="", max_length=1200)
    mode: Literal["review", "auto"] = "review"
    days: int = Field(default=365, ge=7, le=3660)
    cooldown: int = Field(default=3600, ge=0, le=86400)
    daily_limit: int = Field(default=2, ge=1, le=20)

    @model_validator(mode="after")
    def _validate_rule(self):
        if self.kind == "agent" and not self.objective.strip():
            raise ValueError("missing_objective")
        if self.source == "local" and self.topic not in ("return_pct", "drawdown_pct"):
            raise ValueError("unknown_topic")
        if self.operator == "abs_gte" and self.threshold < 0:
            raise ValueError("invalid_threshold")
        return self


class Event(BaseModel):
    """Timestamped numerical observation, with a stable source-scoped key."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source: str = Token
    key: str = Token
    topic: str = Token
    symbol: str = Symbol
    value: float
    as_of: date | None = None
    observed: float = Field(gt=0, le=4102444800)


def _folder():
    folder = get_runtime_root() / "scheduled_research"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextmanager
def _db(write=False):
    # Version 2 already exists on upgraded installations without the
    # notification tables. Install them in the queue's atomic upgrade.
    with open_queue(_folder() / "inbox.db", _SCHEMA, 3) as db:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db


def _insert(db, spec, state="queued", reason="manual", *, event=None, rule=None, session=None, attempt=None):
    key = uuid4().hex
    now = time.time()
    db.execute(
        """INSERT INTO tickets(id,created,updated,state,reason,kind,symbol,payload,event,rule,session,attempt)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (key, now, now, state, reason, spec["kind"], spec["symbol"], json.dumps(spec), event, rule, session, attempt),
    )
    if state == "review":
        record(db, "inbox", key, "review", state)
    return key


def submit(request: Request):
    """Queue a validated user-selected workflow.

    Args:
        request: Historical study or moving-average backtest.

    Returns:
        Durable task ID.
    """
    with _db(True) as db:
        return _insert(db, request.model_dump(mode="json"))


def subscribe(rule: Rule):
    """Enable a subscription or re-enable the identical saved rule.

    Args:
        rule: Explicit policy supplied by a human.

    Returns:
        Stable rule ID.
    """
    with _db(True) as db:
        spec = rule.model_dump_json()
        db.execute("INSERT INTO policies VALUES(?,?,1) ON CONFLICT(spec) DO UPDATE SET enabled=1", (uuid4().hex, spec))
        return db.execute("SELECT id FROM policies WHERE spec=?", (spec,)).fetchone()[0]


def ingest(event: Event, *, internal=False):
    """Evaluate one observation and commit its decisions atomically.

    Args:
        event: Structured input with no action or prompt field.
        internal: Allow the reserved source for verified local results.

    Returns:
        Decision IDs, reused on redelivery.

    Raises:
        ValueError: Conflicting event key or reserved source.
    """
    if event.as_of and event.as_of < date(1981, 1, 1):
        raise ValueError("invalid_date")
    if event.source == "local" and not internal:
        raise ValueError("reserved_source")
    eid = json.dumps([event.source, event.key])
    now = time.time()
    with _db(True) as db:
        prev = db.execute("SELECT body FROM signals WHERE id=?", (eid,)).fetchone()
        if prev:
            if prev[0] != event.model_dump_json():
                raise ValueError("event_conflict")
            return [
                r[0]
                for r in db.execute(
                    "SELECT id FROM tickets WHERE event=? AND json_extract(payload,'$.parent') IS NULL ORDER BY rowid",
                    (eid,),
                )
            ]
        db.execute("INSERT INTO signals VALUES(?,?,?)", (eid, event.model_dump_json(), now))
        ids = []
        for row in db.execute(
            """SELECT * FROM policies WHERE enabled=1
                AND json_extract(spec,'$.source')=? AND json_extract(spec,'$.topic')=?
                AND json_extract(spec,'$.symbol')=?""",
            (event.source, event.topic, event.symbol),
        ):
            rule = Rule.model_validate_json(row["spec"])
            end = min(date.today(), date.fromtimestamp(event.observed), event.as_of or date.today())
            task = dict(
                kind=rule.kind,
                objective=rule.objective,
                symbol=rule.symbol,
                start=str(end - timedelta(days=rule.days)),
                end=str(end),
            )
            match = {
                "gte": event.value >= rule.threshold,
                "lte": event.value <= rule.threshold,
                "abs_gte": abs(event.value) >= rule.threshold,
            }[rule.operator]
            count, last = db.execute(
                """SELECT count(*),max(created) FROM tickets
                WHERE rule=? AND created>? AND state!='ignored'""",
                (row["id"], now - 86400),
            ).fetchone()
            state, reason = "ignored", "threshold"
            if not now - 86400 <= event.observed <= now + 60:
                reason = "stale"
            elif match:
                if count >= rule.daily_limit:
                    reason = "budget"
                elif last and now - last < rule.cooldown:
                    reason = "cooldown"
                else:
                    state = "queued" if rule.mode == "auto" else "review"
                    reason = "matched"
            ids.append(_insert(db, task, state, reason, event=eid, rule=row["id"]))
        if not ids:
            ids.append(_insert(db, dict(kind="event", symbol=event.symbol), "ignored", "unmatched", event=eid))
        return ids


class Direction(BaseModel):
    """A follow-up from the authenticated task owner."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=1200)


def steer(key, direction: Direction):
    """Add owner input or continue a finished investigation.

    Args:
        key: Original research ticket ID.
        direction: Validated user instruction.

    Returns:
        Ticket that will receive the instruction.

    Raises:
        ValueError: Task cannot receive instructions in its current state.
    """
    with _db(True) as db:
        row = db.execute("SELECT * FROM tickets WHERE id=? AND kind='agent'", (key,)).fetchone()
        if not row or row["state"] not in ("queued", "running", "completed"):
            raise ValueError("unavailable")
        if row["state"] == "completed":
            return _continuation(db, row, direction.message, json.loads(row["result"]))
        db.execute("INSERT INTO research_inputs(ticket,message) VALUES(?,?)", (key, direction.message))
        return key


def _continuation(db, row, message, result):
    spec = json.loads(row["payload"])
    spec.update(objective=message, parent=row["id"], prior=(result or {}).get("summary", "")[:3000])
    return _insert(db, spec, reason="followup", event=row["event"])


def change(key, action):
    """Apply one state-checked user action.

    Args:
        key: Rule or ticket ID.
        action: User control verb.

    Raises:
        ValueError: The item changed or the action is unavailable.
    """
    with _db(True) as db:
        if action in ("pause", "resume"):
            changed = db.execute("UPDATE policies SET enabled=? WHERE id=?", (action == "resume", key))
        elif action in ("approve", "retry", "cancel"):
            states = {"approve": ("review",), "retry": ("failed", "interrupted"), "cancel": ("review", "queued")}[
                action
            ]
            row = db.execute("SELECT state,kind FROM tickets WHERE id=?", (key,)).fetchone()
            if row and row["kind"] == "agent" and row["state"] == "running" and action == "cancel":
                db.execute("UPDATE tickets SET state='cancelling',updated=? WHERE id=?", (time.time(), key))
                return
            if not row or row["state"] not in states or row["kind"].startswith("chat_") and action == "retry":
                raise ValueError("unavailable")
            if action == "retry" and row["kind"] == "agent":
                db.execute("UPDATE research_inputs SET delivered=0 WHERE ticket=?", (key,))
            changed = db.execute(
                "UPDATE tickets SET state=?,reason=?,updated=?,started=NULL,result=NULL,run_id=NULL WHERE id=?",
                ("cancelled" if action == "cancel" else "queued", action, time.time(), key),
            )
        else:
            raise ValueError("unavailable")
        if not changed.rowcount:
            raise ValueError("unavailable")


def _digest(value):
    import hashlib

    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _remote_binding(tool):
    from src.tools.mcp import MCPRemoteTool, _make_cache_key
    from src.tools.spawn_agent_tool import is_order_action_name, is_trading_state_tool
    from src.live.registry import is_live_broker

    if type(tool) is not MCPRemoteTool:
        return None
    spec, config = tool._spec, tool._adapter.server_config
    if (
        not spec.operator_readonly
        or not {"*", spec.remote_name}.intersection(config.readonly_tools)
        or is_order_action_name(spec.remote_name)
        or is_trading_state_tool(tool)
        or is_live_broker(spec.server_name, config.url)
        or getattr(spec.annotations, "destructiveHint", None) is True
    ):
        return None
    return dict(
        server=spec.server_name,
        remote=spec.remote_name,
        config=_digest(_make_cache_key(spec.server_name, config)),
        schema=_digest([tool.name, tool.parameters, tool.description]),
    )


def _portable(tool):
    from src.tools import session_bound_tool_classes

    cls = type(tool)
    if cls.__module__ == "src.tools.mcp":
        return _remote_binding(tool) is not None
    return (
        cls.__module__.startswith("src.tools.")
        and not cls.__name__.startswith("_")
        and cls.__qualname__ == cls.__name__
        and cls not in session_bound_tool_classes()
        and (tool.is_readonly is True or tool.name == "backtest")
        and not tool.name.startswith(("trading_", "etoro_", "portfolio_", "paper_", "propose_"))
        and set(vars(tool)) <= {"roots"}
    )


def delegate(tool, args, roots, context):
    """Send a policy-checked interactive tool to a running local worker once.

    Args:
        tool: Registered instance after authorization.
        context: Owner, stop signal and timeout.
        args: Effective arguments from the registry.
        roots: Host's validated file roots.

    Returns:
        Result or None when no transfer was attempted.
    """
    from src.config.paths import get_runs_dir
    from src.scheduling.inbox_worker import online
    from src.tools.path_utils import safe_run_dir

    name = tool.name
    if not args.get("run_dir") or not online() or not _portable(tool):
        return None
    scope, stop, timeout, *work = context
    if not scope.owner_id.startswith("session:") or not scope.attempt_id:
        return None
    path = safe_run_dir(args["run_dir"], roots=roots).resolve()
    if path.parent != get_runs_dir().resolve() or not path.is_dir():
        return None
    try:
        args = json.loads(json.dumps(args, allow_nan=False))
    except (TypeError, ValueError):
        return None
    args["run_dir"] = str(path)
    window = args
    if name == "backtest":
        try:
            window = json.loads((path / "config.json").read_text())
            codes = window.get("codes")
            args = {"run_dir": str(path)}
        except (OSError, ValueError, AttributeError):
            return None
    elif name == "get_market_data":
        if set(args) - {
            "codes",
            "start_date",
            "end_date",
            "warmup_start_date",
            "source",
            "interval",
            "max_rows",
            "adjustment",
            "export_csv",
            "run_dir",
            "_user_date_window",
        }:
            return None
        codes = args.get("codes")
    else:
        codes = [name]
        window = {}
    if not isinstance(codes, list) or not codes or not all(isinstance(s, str) for s in codes):
        return None
    with _db(True) as db:
        control = db.execute("SELECT stopping FROM control").fetchone()
        if not control or control[0] or not online():
            return None
        key = _insert(
            db,
            dict(
                kind="chat_" + name,
                work_id=work[0] if work else None,
                symbol=", ".join(codes)[:100],
                args=args,
                binding=_remote_binding(tool) if type(tool).__module__ == "src.tools.mcp" else None,
                implementation=type(tool).__module__ + "." + type(tool).__qualname__,
                expires=time.time() + timeout if timeout else None,
                start=window.get("evaluation_start_date") or window.get("start_date"),
                end=window.get("end_date"),
            ),
            session=scope.owner_id[8:],
            attempt=scope.attempt_id,
        )
    until = time.monotonic() + timeout if timeout else None
    # Never rerun locally after commit. Closing the API only ends this waiter.
    with _db() as db:
        while not stop.wait(0.04):
            row = db.execute("SELECT state FROM tickets WHERE id=?", (key,)).fetchone()
            if row[0] not in ("queued", "running"):
                reply = _folder() / ("reply-" + key + ".json")
                if reply.is_file() and row[0] in ("completed", "failed"):
                    return reply.read_text(encoding="utf-8")
                break
            if not online() or until and time.monotonic() >= until:
                break
    return json.dumps(
        dict(
            status="error",
            task_id=key,
            outcome="unknown",
            retryable=False,
            message="Check this durable task in the inbox before retrying.",
        )
    )


@lru_cache(maxsize=2)
def _session_records(root, stamp):
    # Every durable update uses atomic replacement in this directory.
    from src.tools.background_store import BackgroundTaskStore

    return BackgroundTaskStore(root).load_all()


def _existing():
    from src.scheduled_research.service import default_store
    from src.scheduling import automation
    # Use disk snapshots without triggering session recovery.

    root = get_runtime_root()
    records, _ = (
        _session_records(root, (root / "background-tasks").stat().st_mtime_ns)
        if (root / "background-tasks").is_dir()
        else ([], [])
    )
    for r in records:
        if r.owner_id.startswith("session:"):
            yield dict(
                id=r.task_id,
                kind="session",
                detached=r.detached,
                symbol=r.command_preview if r.command_preview in {"backtest", "get_market_data"} else r.task_id,
                session=r.owner_id[8:],
                attempt=r.attempt_id,
                state={"timeout": "failed", "error": "failed"}.get(r.status, r.status),
                updated=r.ended_at or r.started_at or r.updated_at,
                reason=r.recovery_reason,
            )
    for job in default_store().load().values():
        if job.executor_kind != "internal":
            yield dict(
                id=job.id,
                kind="scheduled",
                symbol=job.title or job.id,
                session=job.delivery.session_id,
                updated=(job.last_run_at or job.created_at) / 1000,
                state="paused" if job.paused else job.status.value,
            )
    with automation._db() as db:
        for r in db.execute("""SELECT t.id,t.kind,t.label,t.owner,t.expires,t.queued,r.ended,r.outcome
            FROM tasks t LEFT JOIN runs r ON r.seq=(SELECT max(seq) FROM runs WHERE id=t.id)
            WHERE t.present AND (t.owner IS NOT NULL OR t.queued OR r.ended IS NOT NULL)"""):
            state = (
                ("running" if (r["expires"] or 0) > time.time() else "interrupted")
                if r["owner"]
                else ("queued" if r["queued"] else r["outcome"])
            )
            yield dict(id=r["id"], kind=r["kind"], symbol=r["label"], state=state, updated=r["ended"] or 0)


def snapshot(view="all", offset=0, limit=30, *, ticket_id=None):
    """Merge bounded financial receipts with the other task owners.

    Args:
        view: All, attention, active or history.
        offset: First matching row.
        limit: Page length.
        ticket_id: Restrict the result to one ticket without changing the navigation counts.

    Returns:
        Worker, policy and cross-session activity state.
    """
    from src.scheduling.inbox_worker import online
    from src.config.accessor import get_env_config

    with _db() as db:
        db.execute("BEGIN")
        rules = [
            dict(id=r["id"], enabled=bool(r["enabled"]), **json.loads(r["spec"]))
            for r in db.execute("SELECT * FROM policies")
        ]
        groups = {
            "attention": ("failed", "interrupted", "review", "incident", "partial"),
            "active": ("running", "queued", "cancelling"),
        }

        def group(state):
            return next((k for k, v in groups.items() if state in v), "history")

        available = online()
        # Project orphaned tasks immediately. Only a new lock owner may
        # persist the interruption and enable a retry.
        ticket_groups = (
            groups
            if available
            else {"attention": (*groups["attention"], "running"), "active": ("queued", "cancelling")}
        )
        counts = dict.fromkeys((*groups, "history"), 0)
        for state, count in db.execute("SELECT state,count(*) FROM tickets GROUP BY state"):
            counts["attention" if not available and state == "running" else group(state)] += count
        rows = []
        for item in _existing():
            detached = item.pop("detached", False)
            if (
                item["kind"] == "session"
                and db.execute(
                    """SELECT 1 FROM tickets WHERE session=? AND attempt=? AND kind GLOB 'chat_*'
                    AND (json_extract(payload,'$.work_id')=? OR
                         (? AND kind=? AND json_extract(payload,'$.work_id') IS NULL)) LIMIT 1""",
                    (item["session"], item["attempt"], item["id"],
                     not detached and item["symbol"] in ("backtest", "get_market_data"),
                     "chat_" + item["symbol"]),
                ).fetchone()
            ):
                continue
            bucket = group(item["state"])
            counts[bucket] += 1
            if ticket_id is None and view in ("all", bucket):
                rows.append(item)
        # The first N rows of each source suffice for a merged page of N.
        remaining = 1 if ticket_id is not None else offset + limit
        by_id = " AND id=?" if ticket_id is not None else ""
        ids = (ticket_id,) if ticket_id is not None else ()
        for bucket in counts:
            if view not in ("all", bucket) or not remaining or not counts[bucket]:
                continue
            states = ticket_groups.get(bucket, groups["attention"] + groups["active"])
            predicate = "NOT IN" if bucket == "history" else "IN"
            batch = db.execute(
                f"""SELECT id,updated,created,state,reason,kind,symbol,session,attempt,rule,
                run_id,started,tries FROM tickets WHERE state {predicate} ({",".join("?" for _ in states)}){by_id}
                ORDER BY updated DESC,id LIMIT ?""",
                (*states, *ids, remaining),
            ).fetchall()
            remaining -= len(batch)
            for ticket in batch:
                item = dict(ticket)
                if not available and item["state"] == "running":
                    item.update(state="interrupted", reason="worker_lost", recovering=True)
                rows.append(item)
        rows.sort(
            key=lambda r: ({"attention": 0, "active": 1, "history": 2}[group(r["state"])], -r["updated"], r["id"])
        )
        page = rows[offset : offset + limit]
        for r in page:
            if "tries" not in r:
                continue
            row = db.execute(
                """SELECT payload,result,body FROM tickets t LEFT JOIN signals s ON t.event=s.id WHERE t.id=?""",
                (r["id"],),
            ).fetchone()
            spec = json.loads(row["payload"])
            if r["kind"] == "agent":
                r["pending"] = db.execute(
                    "SELECT count(*) FROM research_inputs WHERE ticket=? AND delivered=0", (r["id"],)
                ).fetchone()[0]
                r["parent"] = spec.get("parent")
            r.update(
                objective=spec.get("objective"),
                start=spec.get("start"),
                end=spec.get("end"),
                result=json.loads(row["result"] or "null"),
                event=json.loads(row["body"] or "null"),
            )
        control = db.execute("SELECT stopping FROM control").fetchone()
        return dict(
            worker=available,
            managed=get_env_config().agent_tuning.vibe_trading_managed_worker,
            stopping=bool(available and control and control[0]),
            counts=counts,
            total=len(rows) if ticket_id is not None else (sum(counts.values()) if view == "all" else counts[view]),
            items=page,
            rules=rules,
        )
