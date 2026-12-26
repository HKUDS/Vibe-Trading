"""Daily US close checks owned by the inbox worker, with no separate scheduler."""

import json
import logging
import math
import time
from datetime import UTC, datetime, timedelta

from src.scheduling.inbox import Event, Request, _db, _decision, _insert, _saved_rule

log = logging.getLogger(__name__)


def _sessions(now):
    """Return two completed sessions and the next data availability time."""
    from src.paper.calendar import READY_DELAY, local_day, next_session, session

    day = local_day("us", now)
    completed = []
    while len(completed) < 2:
        current = session("us", day)
        if current and current.closes + READY_DELAY <= now:
            if not current.scheduled:
                raise ValueError("Unconfirmed US session")
            completed.append(day)
        day -= timedelta(days=1)
    following = next_session("us", completed[0] + timedelta(days=1))
    return completed[1], completed[0], (following.closes + READY_DELAY).timestamp()


def _change(symbol, start, end):
    """Read only the two expected daily closes through the worker's data policy."""
    from src.agent.tools import ToolRegistry
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.tools.market_data_tool import MarketDataTool

    request = Request(kind="research", symbol=symbol, start=start, end=end)
    policy = ToolPolicy.from_config(get_env_config())
    if policy.denies("get_market_data"):
        raise PermissionError("policy")
    registry = ToolRegistry(policy=policy)
    reader = MarketDataTool(roots=policy.file_roots)
    reader.research_window = request.daily_window
    registry.register(reader)
    raw = registry.execute(
        "get_market_data",
        dict(
            codes=[symbol],
            start_date=str(start),
            end_date=str(end),
            source=request.price_source,
            interval="1D",
            export_csv=False,
        ),
    )
    rows = json.loads(raw)[symbol]
    if [row["trade_date"][:10] for row in rows] != [str(start), str(end)]:
        raise ValueError("Missing close")
    if not all(math.isfinite(row["close"]) and row["close"] > 0 for row in rows):
        raise ValueError("Invalid close")
    return 100 * (rows[1]["close"] / rows[0]["close"] - 1)


def _record(key, spec, event, due, failure):
    """Recheck consent and commit the signal, decision and next check together."""
    with _db(True) as db:
        row = db.execute(
            """SELECT p.spec,c.day FROM policies p LEFT JOIN close_checks c ON c.rule=p.id
               WHERE p.id=? AND p.enabled=1""",
            (key,),
        ).fetchone()
        if not row or row["spec"] != spec or db.execute("SELECT 1 FROM control WHERE stopping=1").fetchone():
            return
        if failure:
            db.execute(
                """INSERT INTO close_checks(rule,next_check,status) VALUES(?,?,?)
                   ON CONFLICT(rule) DO UPDATE SET next_check=excluded.next_check,status=excluded.status""",
                (key, due, failure),
            )
            return
        day = str(event.as_of)
        if row["day"] and row["day"] >= day:
            db.execute("UPDATE close_checks SET next_check=? WHERE rule=?", (due, key))
            return
        task, state, reason = _decision(db, key, _saved_rule(spec), event, time.time())
        ticket = None
        if state != "ignored":
            eid = json.dumps([event.source, event.key])
            db.execute("INSERT INTO signals VALUES(?,?,?)", (eid, event.model_dump_json(), event.observed))
            ticket = _insert(db, task, state, reason, event=eid, rule=key)
        db.execute(
            "INSERT OR REPLACE INTO close_checks VALUES(?,?,?,?,?,?)",
            (key, due, reason, day, event.value, ticket),
        )


def due_symbol(db):
    """Select one symbol with an active subscription ready for a close check."""
    row = db.execute(
        """SELECT json_extract(p.spec,'$.symbol') FROM policies p LEFT JOIN close_checks c ON c.rule=p.id
           WHERE p.enabled=1 AND json_extract(p.spec,'$.source')='local'
           AND json_extract(p.spec,'$.topic')='close_return_pct'
           AND (c.next_check IS NULL OR c.next_check<=?) ORDER BY c.next_check LIMIT 1""",
        (time.time(),),
    ).fetchone()
    return row[0] if row else None


def check_due(symbol):
    """Share the latest pair of closes among due subscriptions for one symbol.

    Args:
        symbol: US ticker selected by the inbox worker.
    """
    with _db() as db:
        rows = db.execute(
            """SELECT p.id,p.spec FROM policies p LEFT JOIN close_checks c ON c.rule=p.id
               WHERE p.enabled=1 AND json_extract(p.spec,'$.source')='local'
               AND json_extract(p.spec,'$.topic')='close_return_pct'
               AND json_extract(p.spec,'$.symbol')=? AND (c.next_check IS NULL OR c.next_check<=?)""",
            (symbol, time.time()),
        ).fetchall()
    selected = {}
    for row in rows:
        try:
            _saved_rule(row["spec"])
        except ValueError:
            _record(row["id"], row["spec"], None, time.time() + 900, "invalid")
            continue
        selected[row["id"]] = row["spec"]
    if not selected:
        return
    failure = None
    try:
        start, end, due = _sessions(datetime.now(UTC))
        change = _change(symbol, start, end)
        if not math.isfinite(change):
            raise ValueError("Invalid return")
        if due <= time.time():
            return
    except Exception as exc:
        log.warning("US close unavailable (%s)", type(exc).__name__)
        failure = "policy" if isinstance(exc, PermissionError) else "missing_data"
        due = time.time() + timedelta(minutes=15).total_seconds()
    for key, spec in selected.items():
        event = (
            None
            if failure
            else Event(
                source="local",
                topic="close_return_pct",
                symbol=symbol,
                key=f"close.{key}.{end}",
                value=change,
                as_of=end,
                observed=time.time(),
            )
        )
        _record(key, spec, event, due, failure)
