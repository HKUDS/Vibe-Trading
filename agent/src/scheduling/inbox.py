"""Durable financial research requests, event subscriptions and decision receipts."""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
import time
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from src.config.paths import get_runtime_root
from src.notifications.contracts import SCHEMA as NOTICE_SCHEMA, record
from src.scheduling._queue_db import open_queue
from src.research_lab.provenance import evidence_json

_SCHEMA = NOTICE_SCHEMA + """
CREATE TABLE IF NOT EXISTS research_inputs(
 seq INTEGER PRIMARY KEY, ticket TEXT NOT NULL, message TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS pending_inputs ON research_inputs(ticket,delivered,seq);
CREATE TABLE IF NOT EXISTS tickets(
 id TEXT PRIMARY KEY, created REAL, updated REAL, state TEXT, reason TEXT,
 kind TEXT, symbol TEXT, payload TEXT, result TEXT, run_id TEXT,
 session TEXT, attempt TEXT, event TEXT, rule TEXT, started REAL, tries INTEGER DEFAULT 0, emitted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS completed_results(ticket TEXT PRIMARY KEY, digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_completed_results(ticket TEXT PRIMARY KEY);
INSERT OR IGNORE INTO legacy_completed_results(ticket)
 SELECT id FROM tickets WHERE state='completed'
 AND NOT EXISTS(SELECT 1 FROM completed_results c WHERE c.ticket=tickets.id)
 AND (SELECT user_version FROM pragma_user_version)<5;
CREATE INDEX IF NOT EXISTS queue ON tickets(state,created);
CREATE INDEX IF NOT EXISTS linked ON tickets(session,attempt,kind) WHERE session IS NOT NULL;
CREATE INDEX IF NOT EXISTS work_links ON tickets(json_extract(payload,'$.work_id')) WHERE kind GLOB 'chat_*';
CREATE INDEX IF NOT EXISTS timeline ON tickets(updated DESC,id);
CREATE INDEX IF NOT EXISTS event_lookup ON tickets(event);
CREATE INDEX IF NOT EXISTS outbox ON tickets(emitted) WHERE state='completed' AND emitted=0 AND event IS NULL;
CREATE INDEX IF NOT EXISTS budgets ON tickets(rule,created);
CREATE TABLE IF NOT EXISTS policies(id TEXT PRIMARY KEY, spec TEXT UNIQUE, enabled INTEGER);
CREATE INDEX IF NOT EXISTS subscriptions ON policies(json_extract(spec,'$.source'),json_extract(spec,'$.topic'),json_extract(spec,'$.symbol')) WHERE enabled=1;
CREATE TABLE IF NOT EXISTS close_checks(
 rule TEXT PRIMARY KEY, next_check REAL NOT NULL, status TEXT NOT NULL, day TEXT, change_pct REAL, ticket TEXT);
CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, body TEXT, received REAL);
CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY, stopping INTEGER);
"""
Token = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,96}$")
Symbol = Field(pattern=r"^([A-Z][A-Z0-9-]{0,12}\.US|[0-9]{1,5}\.HK|[0-9]{6}\.(SH|SZ))$")


def _weight_symbol(symbol):
    if symbol.endswith(".HK") and re.fullmatch(r"[0-9]{1,5}\.HK", symbol):
        from backtest.engines._market_hooks import hk_counter_currency

        number = int(symbol[:-3])
        symbol = f"{number:04d}.HK"
        if not number or hk_counter_currency(symbol) != "HKD":
            raise ValueError("Choose an HKD counter")
    return symbol


PORTFOLIO_PREFIXES = {
    "portfolio_weight_pp": "weight",
    "portfolio_opposing": "opposing",
    "portfolio_units": "units",
}
PORTFOLIO_TOPICS = tuple(PORTFOLIO_PREFIXES)


def _signal_symbol(symbol, source, topic, kind):
    if symbol.endswith(".US"):
        return symbol
    if source != "local" or topic not in PORTFOLIO_TOPICS or kind != "agent":
        raise ValueError("Use a local portfolio weight Agent rule for HK, SH or SZ")
    return _weight_symbol(symbol)


class Request(BaseModel):
    """A fixed data workflow. No external instructions or executable paths."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    symbol: str = Symbol
    kind: Literal["research", "backtest", "agent"]
    objective: str = Field(default="", max_length=1200)
    start: date
    end: date

    @property
    def daily_window(self) -> tuple[str, date, date, str]:
        """Return the fixed symbol, session boundaries and source for daily tools."""
        return self.symbol, self.start, self.end, self.price_source

    @property
    def price_source(self) -> str:
        """Return the data source for the validated research window."""
        return "yfinance" if self.symbol.endswith(".US") else "auto"

    @model_validator(mode="after")
    def _dates(self, info: ValidationInfo):
        event = info.context or {}
        if not self.symbol.endswith(".US"):
            self.symbol = _signal_symbol(self.symbol, event.get("source"), event.get("topic"), self.kind)
            if self.symbol != event.get("symbol"):
                raise ValueError("Mismatched portfolio event")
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
    include_weight_effects: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def _validate_rule(self):
        if self.include_weight_effects and (self.source, self.topic, self.kind) != ("local", "portfolio_weight_pp", "agent"):
            raise ValueError("Weight effects require a local portfolio Agent rule")
        self.symbol = _signal_symbol(self.symbol, self.source, self.topic, self.kind)
        if self.kind == "agent" and not self.objective.strip():
            raise ValueError("missing_objective")
        if self.topic in ("portfolio_opposing", "portfolio_units") and (
            self.source != "local" or self.kind != "agent" or self.operator != "abs_gte" or self.threshold != 1
        ):
            raise ValueError("Unit change signals require a local Agent rule with abs_gte 1")
        if self.source == "local" and self.topic not in ("close_return_pct", "return_pct", "drawdown_pct", *PORTFOLIO_TOPICS):
            raise ValueError("unknown_topic")
        if self.operator == "abs_gte" and self.threshold < 0:
            raise ValueError("invalid_threshold")
        return self


class WeightEffects(BaseModel):
    """Only signed percentage points may accompany an opted-in weight signal."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    price: float
    fx: float
    inventory: float
    denominator: float


def _weight_units(delta):
    """Express the same signed weight observation without inferring any cause."""
    return {
        "observed_weight_change_percentage_points": delta,
        "equivalent_basis_points": format(Decimal(str(delta)) * 100, "f"),
    }


def _weight_reconciliation(parts, delta):
    total = math.fsum(parts.values())
    largest = max(map(abs, parts.values()))
    return {
        "observed_pp": delta,
        "sum_pp": total,
        "matches": math.isclose(total, delta, rel_tol=0, abs_tol=1e-6),
        "largest_by_magnitude": [key for key, value in parts.items() if abs(value) == largest],
    }


def _checked_effects(parts, delta):
    values = WeightEffects.model_validate(parts).model_dump()
    if not _weight_reconciliation(values, delta)["matches"]:
        raise ValueError("weight_effects_mismatch")
    return values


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

    @model_validator(mode="before")
    @classmethod
    def _check_portfolio_numbers(cls, data):
        # The worker sends the stored JSON to the model. Do not validate a
        # coerced float while forwarding a string or boolean from that JSON.
        if (isinstance(data, dict) and data.get("source") == "local"
                and data.get("topic") in PORTFOLIO_TOPICS
                and any(type(data.get(field)) not in (int, float) for field in ("value", "observed"))):
            raise ValueError("Invalid portfolio observation")
        return data

    @model_validator(mode="after")
    def _validate_symbol(self):
        self.symbol = _signal_symbol(self.symbol, self.source, self.topic, "agent")
        return self


def _folder():
    folder = get_runtime_root() / "scheduled_research"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextmanager
def _db(write=False):
    with open_queue(_folder() / "inbox.db", _SCHEMA, 6) as db:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db


def _portfolio_consent(ticket, rule, policy, event, task):
    """Bind the exact task to its local subscription without sharing the policy."""
    from hashlib import sha256

    fields = [ticket, rule, policy, event, {k: v for k, v in task.items() if k != "portfolio_consent"}]
    return sha256(json.dumps(fields, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _insert(db, spec, state="queued", reason="manual", *, event=None, rule=None, session=None, attempt=None):
    key = uuid4().hex
    if rule and (policy := _weight_rule(db, rule)):
        spec = dict(spec, portfolio_consent=_portfolio_consent(key, rule, policy["spec"], event, spec))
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
        # Preserve the exact unique key of rules saved before the opt-in existed.
        spec = rule.model_dump_json(exclude=None if rule.include_weight_effects else {"include_weight_effects"})
        db.execute("INSERT INTO policies VALUES(?,?,1) ON CONFLICT(spec) DO UPDATE SET enabled=1", (uuid4().hex, spec))
        return db.execute("SELECT id FROM policies WHERE spec=?", (spec,)).fetchone()[0]


def _saved_rule(raw):
    """Read stored permissions without filling in missing approval or budget settings."""
    try:
        fields = evidence_json(raw)
        # Only the opt-in breakdown flag was absent from legacy subscriptions.
        if not isinstance(fields, dict) or Rule.model_fields.keys() - fields.keys() - {"include_weight_effects"}:
            raise ValueError
        rule = Rule.model_validate(fields, strict=True)
        if rule.symbol != fields["symbol"]:
            raise ValueError
        return rule
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid subscription. Pause this rule and create a new one.") from exc


def _saved_signal(raw):
    try:
        return Event.model_validate(evidence_json(raw))
    except (TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid observation") from exc


def portfolio_subscriptions(topic: str = "portfolio_weight_pp") -> dict[str, bool]:
    """Find explicit subscriptions without initializing an unused inbox.

    Args:
        topic: Local observation type to collect.

    Returns:
        Active symbols mapped to whether any rule requests a breakdown.
    """
    if not (get_runtime_root() / "scheduled_research" / "inbox.db").is_file():
        return {}
    with _db() as db:
        subscriptions = {}
        for row in db.execute(
            """SELECT spec FROM policies WHERE enabled=1
               AND json_extract(spec,'$.source')='local' AND json_extract(spec,'$.topic')=?""", (topic,)
        ):
            try:
                rule = _saved_rule(row["spec"])
            except ValueError:
                continue
            subscriptions[rule.symbol] = subscriptions.get(rule.symbol, False) or rule.include_weight_effects
        return subscriptions


def _decision(db, rule_id, rule, event, now):
    """Apply the same observation, approval and rolling limits to each source."""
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
        WHERE rule=? AND created>? AND state!='ignored' AND json_extract(payload,'$.parent') IS NULL""",
        (rule_id, now - 86400),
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
    return task, state, reason


def ingest(event: Event, *, internal=False, weight_effects=None):
    """Evaluate one observation and commit its decisions atomically.

    Args:
        event: Structured input with no action or prompt field.
        internal: Allow the reserved source for verified local results.
        weight_effects: Local numeric breakdown, copied only to opted-in tasks.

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
            try:
                rule = _saved_rule(row["spec"])
            except ValueError:
                continue
            task, state, reason = _decision(db, row["id"], rule, event, now)
            if internal and rule.include_weight_effects and weight_effects is not None and state != "ignored":
                task["weight_effects"] = _checked_effects(weight_effects, event.value)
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
    with _owner_action(key), _db(True) as db:
        row = db.execute("SELECT * FROM tickets WHERE id=? AND kind='agent'", (key,)).fetchone()
        if not row or row["state"] not in ("queued", "running", "completed"):
            raise ValueError("unavailable")
        if row["state"] == "completed":
            return _continuation(db, row, direction.message)
        db.execute("INSERT INTO research_inputs(ticket,message) VALUES(?,?)", (key, direction.message))
        return key


class WeightRevoked(ValueError):
    """A queued portfolio investigation no longer has permission or evidence."""


def _weight_rule(db, key):
    return db.execute(
        """SELECT enabled,spec FROM policies WHERE id=? AND json_extract(spec,'$.source')='local'
           AND json_extract(spec,'$.topic') IN (SELECT value FROM json_each(?))""", (key, json.dumps(PORTFOLIO_TOPICS)),
    ).fetchone()


def _require_weight_scope(rule, spec, signal, effects):
    """Verify a weight observation and its consent against local snapshots."""
    from src.portfolio.service import PortfolioService

    if (signal.topic != rule.topic or signal.symbol != rule.symbol or spec["symbol"] != rule.symbol or spec["kind"] != rule.kind
            or (effects is not None and not rule.include_weight_effects)
            or not PortfolioService().weight_observation_matches(signal, effects)):
        raise WeightRevoked


def _active_weight_rule(db, key):
    policy = _weight_rule(db, key)
    if not policy or not policy["enabled"]:
        raise WeightRevoked
    return _saved_rule(policy["spec"])


def _ticket_payload(db, ticket, row):
    """Reject damaged task data before display, dispatch or project filing."""
    policy = _weight_rule(db, row["rule"]) if row["rule"] else None
    try:
        task = evidence_json(row["payload"])
        if not isinstance(task, dict):
            raise ValueError
        if policy and task.get("portfolio_consent") != _portfolio_consent(
            ticket, row["rule"], policy["spec"], row["event"], task
        ):
            raise WeightRevoked
        # The owner can read historical text without an active subscription.
        # Displaying the separate breakdown still requires its original grant.
        if "weight_effects" in task:
            if not policy or not _saved_rule(policy["spec"]).include_weight_effects:
                raise WeightRevoked
            WeightEffects.model_validate(task["weight_effects"])
        return task
    except (ValueError, TypeError, RecursionError, ArithmeticError) as exc:
        if policy or isinstance(exc, WeightRevoked):
            raise WeightRevoked("weight_revoked") from exc
        raise ValueError("Invalid inbox task. Check the original request.") from exc


def _weight_lineage(db, ticket, row, *, check_files=True):
    """Check the copied excerpt against every completed receipt in this subscription."""
    try:
        spec = _ticket_payload(db, ticket, row)
        scope = (row["rule"], row["event"])
        if not _weight_rule(db, row["rule"]):
            raise WeightRevoked
        if _prior_receipts(db, ticket, spec, scope=scope, check_files=check_files) != "matches":
            raise WeightRevoked
        return spec
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise WeightRevoked("weight_revoked") from exc


@contextmanager
def _owner_action(key):
    """Hold the portfolio scope stable through an owner action on a weight ticket."""
    if not key:
        yield
        return
    with _db() as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT t.rule,t.event,t.payload,s.body,t.kind,t.state,t.result FROM tickets t LEFT JOIN signals s ON t.event=s.id
               WHERE t.id=?""", (key,),
        ).fetchone()
        policy = _weight_rule(db, row["rule"]) if row else None
        if policy:
            spec = _weight_lineage(db, key, row)
        elif row and ((row["event"] and not row["body"])
                      or "portfolio_consent" in _ticket_payload(db, key, row)):
            raise WeightRevoked("weight_revoked")
        elif row and row["body"]:
            signal = _saved_signal(row["body"])
            if signal.source == "local" and signal.topic in PORTFOLIO_TOPICS:
                raise WeightRevoked("weight_revoked")
        if row and row["state"] == "completed":
            try:
                _checked_result(db, key, row, completed_agent=row["kind"] == "agent")
            except ValueError as exc:
                if policy:
                    raise WeightRevoked("weight_revoked") from exc
                raise
    if not policy:
        yield
        return
    if not policy["enabled"]:
        raise ValueError("unavailable")
    from src.portfolio.config import PortfolioSettingsStore

    # Refresh takes the connection lock before publishing to the inbox. Never
    # wait for it inside a queue transaction. Dispatch still rechecks consent.
    with PortfolioSettingsStore().connection_store._locked():
        try:
            rule = _saved_rule(policy["spec"])
            event = _saved_signal(row["body"])
            if row["event"] != json.dumps([event.source, event.key]):
                raise WeightRevoked
            effects = _checked_effects(spec["weight_effects"], event.value) if "weight_effects" in spec else None
            _require_weight_scope(rule, spec, event, effects)
        except (OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise WeightRevoked("weight_revoked") from exc
        yield


def _check_weight_ticket(ticket, event):
    """Return the exact verified signal body to pin through receipt commit."""
    try:
        with _db() as db:
            db.execute("BEGIN")
            row = db.execute(
                """SELECT t.rule,t.state,t.payload,t.event,s.body FROM tickets t
                   LEFT JOIN signals s ON t.event=s.id WHERE t.id=?""", (ticket,),
            ).fetchone()
            if not row or row["state"] not in ("queued", "running"):
                raise WeightRevoked
            rule = _active_weight_rule(db, row["rule"])
            spec = _weight_lineage(db, ticket, row)
        signal = Event.model_validate({k: v for k, v in event.items() if k != "weight_effects"})
        if (_saved_signal(row["body"]) != signal
                or row["event"] != json.dumps([signal.source, signal.key])
                or spec.get("weight_effects") != event.get("weight_effects")):
            raise WeightRevoked
        _require_weight_scope(rule, spec, signal, event.get("weight_effects"))
        return row["body"]
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise WeightRevoked("weight_revoked") from exc


_PRIOR_LIMIT = 3000


def _prior_excerpt(summary):
    """Keep the conclusion and final caveats within the existing prompt budget."""
    if len(summary) <= _PRIOR_LIMIT:
        return summary
    marker = "\n[… middle omitted …]\n"
    available = _PRIOR_LIMIT - len(marker)
    return summary[:available // 2] + marker + summary[-(available - available // 2):]


def _continuation(db, row, message):
    parent = db.execute(_INVESTIGATION_QUERY, (row["id"],)).fetchone()
    if not parent:
        raise ValueError("unavailable")
    result = _checked_result(db, row["id"], parent, completed_agent=True)
    policy = _weight_rule(db, row["rule"])
    if policy and not policy["enabled"]:
        raise ValueError("unavailable")
    if policy and _investigation_files(row["id"], result) not in (None, "matches"):
        raise WeightRevoked("weight_revoked")
    spec = evidence_json(row["payload"])
    spec.update(objective=message, parent=row["id"], parent_receipt_sha256=_receipt_hash(parent),
                prior=_prior_excerpt(result["summary"]))
    return _insert(db, spec, reason="followup", event=row["event"], rule=row["rule"] if policy else None)


def change(key, action):
    """Apply one state-checked user action.

    Args:
        key: Rule or ticket ID.
        action: User control verb.

    Raises:
        ValueError: The item changed or the action is unavailable.
    """
    with _owner_action(key if action in ("approve", "retry") else None), _db(True) as db:
        if action in ("pause", "resume"):
            if action == "resume":
                current = db.execute("SELECT spec FROM policies WHERE id=?", (key,)).fetchone()
                if current:
                    _saved_rule(current["spec"])
            changed = db.execute("UPDATE policies SET enabled=? WHERE id=?", (action == "resume", key))
            if action == "pause" and _weight_rule(db, key):
                db.execute(
                    """UPDATE tickets SET state=CASE WHEN state='running' THEN 'cancelling' ELSE 'cancelled' END,
                       reason='cancel',result=NULL,updated=? WHERE rule=? AND state IN ('queued','running')""",
                    (time.time(), key),
                )
        elif action in ("approve", "retry", "cancel"):
            states = {"approve": ("review",), "retry": ("failed", "interrupted"), "cancel": ("review", "queued")}[
                action
            ]
            row = db.execute("SELECT state,kind,rule FROM tickets WHERE id=?", (key,)).fetchone()
            if row and action != "cancel":
                policy = _weight_rule(db, row["rule"])
                if policy and not policy["enabled"]:
                    raise ValueError("unavailable")
            if row and row["kind"] == "agent" and row["state"] == "running" and action == "cancel":
                db.execute("UPDATE tickets SET state='cancelling',result=NULL,updated=? WHERE id=?", (time.time(), key))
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


def _result_digest(ticket, row, result):
    """Bind the exact stored request and response to the completing worker's ticket."""
    return _digest([ticket, row["payload"], row["rule"], row["event"], result])


def _matches_completion(db, ticket, row):
    """Require current completion digests while preserving pre-upgrade receipts."""
    pin = db.execute("SELECT digest FROM completed_results WHERE ticket=?", (ticket,)).fetchone()
    if pin is not None:
        return pin[0] == _result_digest(ticket, row, row["result"])
    state = db.execute("SELECT state FROM tickets WHERE id=?", (ticket,)).fetchone()
    if state is None:
        return False
    if state[0] != "completed":
        return True
    # Read-only project checks must also work before the queue is upgraded.
    if db.execute("PRAGMA user_version").fetchone()[0] < 5:
        return True
    return db.execute("SELECT 1 FROM legacy_completed_results WHERE ticket=?", (ticket,)).fetchone() is not None


def _checked_result(db, ticket, row, *, completed_agent=False):
    """Keep damaged receipts out of the inbox, follow-ups and local triggers."""
    try:
        if not _matches_completion(db, ticket, row):
            raise ValueError("Research result changed or its completion evidence is missing. Review the original run and repeat the study.")
        result = evidence_json(row["result"]) if row["result"] is not None else None
        if result is not None:
            if not isinstance(result, dict):
                raise ValueError("Invalid research result")
            json.dumps(result, allow_nan=False)
        if completed_agent:
            if not result or not _has_conclusion(result.get("summary")):
                raise ValueError("Missing investigation conclusions")
            for key, kind in (("variants", dict), ("timeline", dict), ("evidence", str)):
                items = result.get(key, [])
                if not isinstance(items, list) or not all(isinstance(item, kind) for item in items):
                    raise ValueError("Invalid investigation evidence")
        return result
    except (TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid research result. Check the original run.") from exc


def _receipt_hash(row):
    return _digest([row[key] for key in ("payload", "result", "body")])


def _has_conclusion(text):
    """Reject empty findings and leaked calls, including historical receipts."""
    from src.product.tool_results import _looks_like_tool_call_syntax

    if not isinstance(text, str) or not text.strip() or _looks_like_tool_call_syntax(text):
        return False
    body = text.strip()
    if body.startswith("```"):
        body = body.partition("\n")[2].lstrip()
    if body.startswith("{"):
        try:
            first, _ = json.JSONDecoder().raw_decode(body)
        except (ValueError, RecursionError):
            return True
        if isinstance(first.get("name"), str) and "arguments" in first:
            return False
    return True


_INVESTIGATION_QUERY = """SELECT t.payload,t.result,t.rule,t.event,s.body FROM tickets t
    LEFT JOIN signals s ON t.event=s.id WHERE t.id=? AND t.kind='agent' AND t.state='completed'"""


def receipt_status(ticket: str, expected: str) -> str:
    """Check a filed receipt without creating a queue or returning any private fields.

    Args:
        ticket: Filed investigation ID.
        expected: Digest stored in the project revision.

    Returns:
        Whether the original completed task still matches its filed digest.
    """
    return receipt_checks({"ticket_id": ticket, "receipt_sha256": expected})["receipt"]


def _filed_weight_status(db, row, evidence):
    from src.portfolio.store import archived_weight_status
    import sqlite3

    try:
        rule = _active_weight_rule(db, row["rule"])
        _weight_lineage(db, evidence["ticket_id"], row, check_files=False)
        event = _saved_signal(row["body"])
        if (rule.symbol != event.symbol or rule.kind != "agent"
                or event.source != "local" or event.topic != rule.topic):
            return "unavailable"
        if row["event"] != json.dumps([event.source, event.key]):
            return "changed"
        if not _same_record(event.model_dump(mode="json", exclude={"key"}), evidence.get("trigger")):
            return "changed"
        if "weight_reconciliation" in evidence and "weight_effects" not in evidence:
            return "changed"
        if "weight_effects" in evidence:
            if not rule.include_weight_effects:
                return "unavailable"
            task = evidence_json(row["payload"])
            effects = _checked_effects(task["weight_effects"], event.value)
            if not _same_record(effects, evidence["weight_effects"]) or not _same_record(
                _weight_reconciliation(effects, event.value), evidence.get("weight_reconciliation")
            ):
                return "changed"
        parts = event.key.split(":")
        prefix = PORTFOLIO_PREFIXES.get(event.topic)
        if (len(parts) != 4 or parts[0] != prefix or parts[2] != event.symbol
                or not re.fullmatch("[0-9a-f]{32}", parts[3])):
            return "no_baseline"
        from src.portfolio.service import PortfolioService

        return archived_weight_status(
            parts[1], parts[3],
            reproduce=lambda start, end: PortfolioService.snapshot_signal_matches(
                start, end, event, evidence.get("weight_effects"),
            ),
        )
    except (sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError):
        return "unavailable"


def _investigation_record(ticket, digest, task, result, event):
    """Project only the shared fields of a receipt, without opt-in contributions."""
    evidence = dict(kind="investigation", ticket_id=ticket, receipt_sha256=digest,
                    symbol=task["symbol"], start=task["start"], end=task["end"],
                    model=result.get("model"), tools=result.get("evidence", []))
    if task.get("parent"):
        evidence["parent_ticket_id"] = task["parent"]
    if event is not None:
        evidence["trigger"] = event.model_dump(mode="json", exclude={"key"})
        if event.source == "local" and event.topic == "portfolio_weight_pp":
            evidence["weight_change"] = _weight_units(event.value)
    variants = []
    for variant in result.get("variants", []):
        variants.append({k: variant[k] for k in ("run_id", "fast", "slow", "report_sha256") if k in variant})
    evidence["variants"] = variants
    return evidence


def _same_record(left, right):
    """Compare JSON field types too, including a boolean substituted for a number."""
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def _investigation_text(task, result):
    """Render the same question and conclusion for filing and revision comparison."""
    return (task["objective"] + "\n\n" + result["summary"]).strip()


def _ticket_run(ticket, run):
    """Match the original inbox directory or a collision-safe retry directory."""
    pattern = r"[0-9]{8}_[0-9]{6}_" + re.escape(ticket[:10]) + r"(?:_[0-9a-f]{32})?"
    return isinstance(run, str) and re.fullmatch(pattern, run) is not None


def _market_files(ticket, result):
    """Recheck local source bytes without trusting stored paths or refetching data."""
    import hashlib
    from src.projects.lifecycle import local_run

    if not isinstance(result, dict):
        return "changed"
    evidence, timeline = result.get("evidence", []), result.get("timeline", [])
    if (not isinstance(evidence, list) or not all(isinstance(name, str) for name in evidence)
            or not isinstance(timeline, list)
            or not all(isinstance(item, dict) and isinstance(item.get("tool", ""), str) for item in timeline)):
        return "changed"
    market_tools = {"get_market_data", "technical_indicators"}
    tools = market_tools.intersection(evidence)
    items = [item for item in timeline if item.get("tool") in market_tools and item.get("status") == "completed"]
    completed = {item["tool"] for item in items}
    if completed - tools:
        return "changed"
    if not tools:
        return None
    run = result.get("market_run")
    if not run:
        return "no_baseline"
    if not _ticket_run(ticket, run):
        return "changed"
    if completed != tools:
        return "no_baseline"
    try:
        folder = local_run(run) / "tool-results"
        if folder.is_symlink():
            return "unavailable"
        seen = set()
        for item in items:
            digest, csv = item.get("input_sha256"), item.get("csv_sha256")
            if not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in (digest, csv)):
                return "no_baseline"
            if (digest, csv) in seen:
                continue
            seen.add((digest, csv))
            root = folder / digest
            if root.is_symlink():
                return "unavailable"
            for name, expected in (("result.json", digest), ("bars.csv", csv)):
                path = root / name
                if path.is_symlink() or not path.is_file():
                    return "unavailable"
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        return "changed"
    except (OSError, ValueError, RuntimeError):
        return "unavailable"
    return "matches"


def _backtest_metrics(card):
    """Keep only the scalar metrics recorded for an inbox variant."""
    metrics = card.get("metrics")
    if not isinstance(metrics, dict):
        return {}
    return {key: metrics[key] for key in ("total_return", "max_drawdown", "sharpe", "trade_count", "benchmark_return")
            if type(metrics.get(key)) in (int, float)}


def _investigation_files(ticket, result):
    """Check the original investigation's input files and every successful backtest."""
    from src.projects.lifecycle import local_run, verify_report

    market = _market_files(ticket, result)
    if market not in (None, "matches"):
        return market
    variants = result.get("variants", [])
    if not isinstance(variants, list):
        return "changed"
    completed = [item for item in result.get("timeline", [])
                 if item.get("tool") == "backtest" and item.get("status") == "completed"]
    count = len(completed)
    if "backtest" not in result.get("evidence", []):
        return "changed" if variants or count else market
    if not variants or not count:
        return "no_baseline"
    if count != len(variants):
        return "changed"
    root = result.get("market_run")
    if not isinstance(root, str):
        return "no_baseline"
    if not _ticket_run(ticket, root):
        return "changed"
    # Parallel calls may finish out of order. Older timelines only named the tool.
    pins = ("run_id", "fast", "slow", "report_sha256")
    bound = any(key in item for item in completed for key in pins)
    seen = set()
    periods = set()
    for variant in variants:
        if not isinstance(variant, dict):
            return "changed"
        run, digest = variant.get("run_id"), variant.get("report_sha256")
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            return "no_baseline"
        if not isinstance(run, str) or run in seen:
            return "changed"
        fast, slow = variant.get("fast"), variant.get("slow")
        if type(fast) is not int or type(slow) is not int or not 1 <= fast < slow <= 200:
            return "changed"
        if bound and not any(all(item.get(k) == variant[k] for k in pins) for item in completed):
            return "changed"
        if (fast, slow) in periods:
            return "changed"
        periods.add((fast, slow))
        if (fast, slow) == (20, 60):
            if run != root:
                return "changed"
        elif not re.fullmatch(re.escape(root) + r"_[0-9a-f]{8}", run):
            return "changed"
        seen.add(run)
        try:
            card = verify_report(local_run(run), digest)
            metrics = _backtest_metrics(card)
            if not metrics or not _same_record(_backtest_metrics({"metrics": variant}), metrics):
                return "changed"
        except (OSError, ValueError, RuntimeError):
            return "unavailable"
    return "matches"


def _prior_receipts(db, ticket, task, *, scope=None, check_files=False):
    """Verify each earlier receipt and the excerpt used for the next question."""
    seen = {ticket}
    while task.get("parent"):
        parent = task["parent"]
        if not isinstance(parent, str) or parent in seen:
            return "changed"
        seen.add(parent)
        digest = task.get("parent_receipt_sha256")
        if digest is None:
            return "no_baseline"
        row = db.execute(_INVESTIGATION_QUERY, (parent,)).fetchone()
        if row is None:
            return "unavailable"
        if scope is not None and (row["rule"], row["event"]) != scope:
            return "changed"
        if _receipt_hash(row) != digest:
            return "changed"
        result = evidence_json(row["result"]) or {}
        if check_files:
            status = _investigation_files(parent, result)
            if status and status != "matches":
                return status
        summary = result.get("summary", "")
        # Older receipts pinned the first 3,000 characters only.
        if task.get("prior") not in (_prior_excerpt(summary), summary[:_PRIOR_LIMIT]):
            return "changed"
        task = evidence_json(row["payload"])
    if "prior" in task or "parent_receipt_sha256" in task:
        return "changed"
    return "matches"


def receipt_checks(evidence: dict, *, note_text: str | None = None) -> dict:
    """Recheck an archived investigation and the snapshots behind a filed weight signal.

    Args:
        evidence: Evidence from a verified owner revision.
        note_text: Selected note body to compare only after matching the receipt.

    Returns:
        Receipt status and optional historical snapshot status, without private identifiers.
    """
    ticket, expected = evidence.get("ticket_id"), evidence.get("receipt_sha256")
    from contextlib import closing
    import sqlite3

    if not isinstance(expected, str) or not re.fullmatch("[a-f0-9]{64}", expected):
        return {"receipt": "no_baseline"}
    if not isinstance(ticket, str) or not re.fullmatch("[a-f0-9]{32}", ticket):
        return {"receipt": "unavailable"}
    path = get_runtime_root() / "scheduled_research" / "inbox.db"
    try:
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            return {"receipt": "unavailable"}
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            row = db.execute(_INVESTIGATION_QUERY, (ticket,)).fetchone()
            if not row:
                return {"receipt": "unavailable"}
            if _receipt_hash(row) != expected:
                return {"receipt": "changed"}
            # Project reads open the database read-only, even before the inbox upgrades it.
            if db.execute("PRAGMA user_version").fetchone()[0] >= 4 and not _matches_completion(db, ticket, row):
                return {"receipt": "changed"}
            checks = {"receipt": "matches"}
            if note_text is None and evidence.keys() == {"ticket_id", "receipt_sha256"}:
                return checks
            task, result = evidence_json(row["payload"]), evidence_json(row["result"])
            market = _market_files(ticket, result)
            if market:
                checks["market_files"] = market
            event = _saved_signal(row["body"]) if row["body"] else None
            if task.get("parent"):
                portfolio = event and event.source == "local" and event.topic in PORTFOLIO_TOPICS
                scope = (row["rule"], row["event"]) if portfolio else None
                checks["prior_receipts"] = _prior_receipts(db, ticket, task, scope=scope, check_files=True)
            if note_text is not None:
                original = _investigation_text(task, result)
                checks["note_text"] = "matches" if original == note_text else "changed"
            # The owner can revise evidence while retaining a valid original
            # digest. Check what the revision displays against that same receipt.
            recorded = _investigation_record(ticket, expected, task, result, event)
            private = {"weight_effects", "weight_reconciliation"}
            filed = {k: v for k, v in evidence.items() if k not in private}
            changed = {k for k in recorded.keys() | filed.keys()
                       if k not in recorded or k not in filed or not _same_record(recorded[k], filed[k])}
            checks["details"] = "changed" if changed else "matches"
            if changed:
                # Do not repeat arbitrary keys or private values in diagnostics.
                known = {"symbol", "start", "end", "model", "tools", "parent_ticket_id", "trigger", "weight_change", "variants"}
                checks["changed_fields"] = sorted({k if k in known else "other" for k in changed})
            # Use the original event even if a revision removed its trigger.
            if private.intersection(evidence) or (
                event and event.source == "local" and event.topic in PORTFOLIO_TOPICS
            ):
                checks["snapshots"] = _filed_weight_status(db, row, evidence)
            return checks
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return {"receipt": "unavailable"}


def investigation_note(ticket: str, expected: str | None = None, *, include_weight_effects: bool = False) -> dict:
    """Read an owner-selected completed investigation as unverified project evidence.

    Args:
        ticket: Local inbox ticket ID.
        expected: Optional digest from the displayed inbox receipt.
        include_weight_effects: Owner explicitly shares the four rechecked contributions.

    Returns:
        Note fields without raw tool responses, steering messages or account details.

    Raises:
        ValueError: The investigation is incomplete, changed or unreadable.
    """
    if type(include_weight_effects) is not bool:
        raise ValueError("include_weight_effects must be a boolean")
    if not re.fullmatch("[0-9a-f]{32}", ticket):
        raise ValueError("Invalid investigation ID")
    with _db() as db:
        db.execute("BEGIN")
        row = db.execute(_INVESTIGATION_QUERY, (ticket,)).fetchone()
        if row:
            task = _ticket_payload(db, ticket, row)
            result = _checked_result(db, ticket, row, completed_agent=True)
    if not row:
        raise ValueError("Choose a completed Agent investigation")
    digest = _receipt_hash(row)
    if expected is not None and expected != digest:
        raise ValueError("Investigation changed. Reload the inbox before saving.")
    if row["event"] and not row["body"]:
        raise ValueError("Missing observation. Start a new investigation before filing.")
    event = _saved_signal(row["body"]) if row["body"] else None
    evidence = _investigation_record(ticket, digest, task, result, event)
    if include_weight_effects:
        if not row["body"] or event.source != "local" or event.topic != "portfolio_weight_pp":
            raise ValueError("Select a portfolio weight investigation with a shared breakdown")
        try:
            effects = _checked_effects(task["weight_effects"], event.value)
            with _db() as db:
                db.execute("BEGIN")
                rule = _active_weight_rule(db, row["rule"])
                _weight_lineage(db, ticket, row)
            _require_weight_scope(rule, task, event, effects)
        except (OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError("Cannot reproduce this breakdown under an active rule. "
                             "Check the original account selection or file without the breakdown.") from exc
        evidence["weight_effects"] = effects
        evidence["weight_reconciliation"] = _weight_reconciliation(effects, event.value)
    return dict(subject=f"{task['symbol']} · {task['objective'][:150]}",
                content=_investigation_text(task, result),
                universe=task["symbol"], data_as_of=task["end"], evidence=[evidence])


def _ticket_signal(row):
    """Do not let a damaged signal invalidate the entire inbox page."""
    if not row["body"]:
        return None
    try:
        event = _saved_signal(row["body"])
        if row["event"] == json.dumps([event.source, event.key]):
            return event.model_dump(mode="json")
    except (ValueError, TypeError):
        pass
    return None


def snapshot(view="all", offset=0, limit=30, *, for_chat=False, ticket_id=None):
    """Merge bounded financial receipts with the other task owners.

    Args:
        view: All, attention, active or history.
        offset: First matching row.
        limit: Page length.
        for_chat: Limit private investigations to status fields in other chats.
        ticket_id: Restrict results to one inbox ticket, keeping the navigation counts.

    Returns:
        Worker, policy and cross-session activity state.
    """
    from src.scheduling.inbox_worker import online
    from src.config.accessor import get_env_config

    with _db() as db:
        db.execute("BEGIN")
        rules = []
        private_rules = set()
        for row in db.execute(
            """SELECT p.*, c.day, c.change_pct, c.next_check, c.status, c.ticket
               FROM policies p LEFT JOIN close_checks c ON c.rule=p.id"""
        ):
            summary = dict(id=row["id"], enabled=bool(row["enabled"]))
            try:
                policy = _saved_rule(row["spec"])
            except ValueError:
                private_rules.add(row["id"])
                rules.append(dict(summary, evidence_unavailable=True))
                continue
            if for_chat and policy.source == "local" and policy.topic in PORTFOLIO_TOPICS:
                private_rules.add(row["id"])
                rules.append(dict(summary, topic=policy.topic))
            else:
                if policy.source == "local" and policy.topic == "close_return_pct" and row["status"]:
                    summary["check"] = {k: row[k] for k in ("day", "change_pct", "next_check", "status", "ticket")}
                rules.append(dict(summary, **policy.model_dump(exclude_unset=True)))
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
            else {"attention": (*groups["attention"], "running"), "active": ("queued",)}
        )
        counts = dict.fromkeys((*groups, "history"), 0)
        for state, count in db.execute("SELECT state,count(*) FROM tickets GROUP BY state"):
            bucket = next((key for key, states in ticket_groups.items() if state in states), "history")
            counts[bucket] += count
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
        # A notification identifies a ticket, never an ordinal or an external
        # session with a coincidentally identical id. Reuse all checks below.
        remaining = 1 if ticket_id is not None else offset + limit
        by_id = " AND id=?" if ticket_id is not None else ""
        ids = (ticket_id,) if ticket_id is not None else ()
        for bucket in counts:
            if view not in ("all", bucket) or not remaining or not counts[bucket]:
                continue
            states = ticket_groups.get(bucket, ticket_groups["attention"] + ticket_groups["active"])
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
                elif not available and item["state"] == "cancelling":
                    item.update(state="cancelled", reason="cancel")
                rows.append(item)
        rows.sort(
            key=lambda r: ({"attention": 0, "active": 1, "history": 2}[group(r["state"])], -r["updated"], r["id"])
        )
        page = rows[offset : offset + limit]
        for r in page:
            if "tries" not in r:
                continue
            row = db.execute(
                """SELECT payload,result,body,t.event,t.rule FROM tickets t LEFT JOIN signals s ON t.event=s.id WHERE t.id=?""",
                (r["id"],),
            ).fetchone()
            signal = _ticket_signal(row)
            try:
                spec = _ticket_payload(db, r["id"], row)
                if row["event"] and not signal:
                    # Owners can still read an old conclusion when its source
                    # signal is gone. A missing signal grants no new work.
                    r["evidence_unavailable"] = True
                result = None
                if r["state"] not in ("cancelling", "cancelled"):
                    result = _checked_result(db, r["id"], row,
                                             completed_agent=r["kind"] == "agent" and r["state"] == "completed")
                if signal and "weight_effects" in spec:
                    _checked_effects(spec["weight_effects"], signal["value"])
            except (ValueError, ArithmeticError):
                spec = None
                if not for_chat:
                    r.update(evidence_unavailable=True, event=None, result=None, run_id=None)
                    continue
            # The rule or signal can disappear independently of a durable
            # ticket. Retain privacy even for pre-consent follow-ups.
            if for_chat and (
                spec is None or r["rule"] in private_rules or "portfolio_consent" in spec or "weight_effects" in spec
                or (not signal and (row["event"] or r["rule"]))
                or (signal and signal["source"] == "local" and signal["topic"] in PORTFOLIO_TOPICS)
            ):
                for field in set(r) - {"id", "kind", "state", "reason", "updated", "tries", "rule"}:
                    del r[field]
                continue
            if r["kind"] == "agent":
                r["pending"] = db.execute(
                    "SELECT count(*) FROM research_inputs WHERE ticket=? AND delivered=0", (r["id"],)
                ).fetchone()[0]
                r["parent"] = spec.get("parent")
                if r["state"] == "completed":
                    r["receipt_sha256"] = _receipt_hash(row)
            r.update(
                objective=spec.get("objective"),
                start=spec.get("start"),
                end=spec.get("end"),
                result=result,
                event=signal,
            )
            if signal and signal["source"] == "local" and signal["topic"] == "portfolio_weight_pp":
                r["weight_change"] = _weight_units(signal["value"])
                if r["kind"] == "agent" and "weight_effects" in spec:
                    r["weight_effects"] = spec["weight_effects"]
                    r["weight_reconciliation"] = _weight_reconciliation(r["weight_effects"], signal["value"])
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
