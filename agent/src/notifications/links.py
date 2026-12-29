"""Resolve private result references only on the authenticated Web surface."""

from contextlib import closing, ExitStack
import json
import re
import sqlite3
from urllib.parse import quote

from src.config.paths import get_runtime_root
from src.notifications.contracts import identity
from src.scheduling.inbox import _db
from src.session.input_rules import SAFE_ID_RE

_UNAVAILABLE = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RuntimeError)


class _Reads:
    """Cache source reads only for one snapshot or one strict click-time lookup."""

    def __init__(self, stack):
        self.stack = stack
        self.cache = {}

    def get(self, key, reader):
        """Read a value once within this request, including unavailable results.

        Args:
            key: Source identity or read operation.
            reader: Local read that may fail closed.

        Returns:
            Cached value, or None when the source cannot be read safely.
        """
        if key not in self.cache:
            try:
                self.cache[key] = reader()
            except _UNAVAILABLE:
                self.cache[key] = None
        return self.cache[key]

    def row(self, parts, key, query):
        """Reuse one read-only connection and one row per source resource.

        Args:
            parts: Fixed database path under the runtime root.
            key: Bound resource identifier.
            query: Internal single-parameter lookup for that source.

        Returns:
            Source row, or None when unavailable.
        """
        def connection():
            path = _file(get_runtime_root(), *parts)
            if path is None:
                return None
            db = self.stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
            db.row_factory = sqlite3.Row
            return db

        def select():
            db = self.get(("db", parts), connection)
            return db.execute(query, (key,)).fetchone() if db is not None else None

        return self.get(("row", parts, key), select)


def _file(root, *parts):
    if root.is_symlink():
        return None
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if path.is_file() else None


def _session(sid):
    if not isinstance(sid, str) or not SAFE_ID_RE.fullmatch(sid):
        return None
    path = _file(get_runtime_root(), "sessions", sid, "session.json")
    if path is None:
        return None
    from src.session.models import Session

    # Do not instantiate SessionService or migrate an archive merely to show a link.
    session = Session.from_dict(json.loads(path.read_text(encoding="utf-8")))
    return "/agent?session=" + quote(sid, safe="") if session.session_id == sid else None


def _href(row, reads):
    source, key = row["source"], row["resource"]
    if not isinstance(key, str) or not SAFE_ID_RE.fullmatch(key):
        return None
    detail = json.loads(row["detail"])
    if not isinstance(detail, dict):
        return None
    if source == "inbox":
        from src.notifications.sources import current

        ticket = reads.row(("scheduled_research", "inbox.db"), key, "SELECT * FROM tickets WHERE id=?")
        if not ticket or ticket["state"] != row["kind"] or detail.get("attempt", ticket["tries"]) != ticket["tries"]:
            return None
        allowed = reads.get(("inbox_permission", key), lambda: current(row, local_history=True))
        return "/scheduled?task=" + quote(key, safe="") if allowed else None
    if source in ("paper", "shadow"):
        account = reads.row(("paper", "paper.db"), key,
                            """SELECT a.hidden,s.account_id,s.ended FROM accounts a
                               LEFT JOIN shadow_links s ON s.account_id=a.id WHERE a.id=?""")
        if not account or account[0] or account[2] is not None or (account[1] is not None) != (source == "shadow"):
            return None
        return "/paper-trading?account=" + quote(key, safe="")
    if source == "scheduled":
        from src.scheduled_research.store import ScheduledResearchJobStore

        # Read without initializing, importing or repairing the scheduler store.
        job_row = reads.row(("scheduled_research", "scheduled_research_jobs.db"), key,
                            "SELECT row FROM jobs WHERE id=?")
        job = reads.get(("job", key), lambda: ScheduledResearchJobStore._decode(job_row[0])) if job_row else None
        if not job or job.id != key or job.created_at != detail.get("created") or job.status.value == "cancelled":
            return None
        if detail.get("session"):
            version = identity(str(job.created_at), detail["session"])
            if row["id"] != identity("scheduled", key, version, row["kind"]):
                return None
            return reads.get(("session", detail["session"]), lambda: _session(detail["session"]))
        return "/scheduled?job=" + quote(key, safe="") + "&created=" + str(job.created_at)
    if source == "desk":
        from src.run_store.models import SwarmRun

        def read_run():
            path = _file(get_runtime_root(), "swarm", "runs", key, "run.json")
            return SwarmRun.model_validate_json(path.read_text(encoding="utf-8")) if path else None

        run = reads.get(("desk", key), read_run)
        if not run or run.id != key or run.kind != "desk" or not run.completed_at:
            return None
        state = "partial" if run.status.value == "completed" and run.report_is_partial else run.status.value
        return "/desk/runs/" + quote(key, safe="") if state == row["kind"] else None
    if source == "duplex":
        from src.tools.background_store import BackgroundTaskStore, TaskRecord

        sid = detail.get("session")
        href = reads.get(("session", sid), lambda: _session(sid))
        if not href:
            return None
        ticket = reads.row(("scheduled_research", "inbox.db"), key, "SELECT * FROM tickets WHERE id=?")
        work = key
        if ticket:
            if not ticket["kind"].startswith("chat_") or ticket["session"] != sid:
                return None
            work = json.loads(ticket["payload"]).get("work_id")
        if not isinstance(work, str) or not re.fullmatch(r"[0-9a-f]{8,64}", work):
            return None
        tasks = BackgroundTaskStore(get_runtime_root())
        path = tasks._path_for(TaskRecord(2, work, "session:" + sid, "completed", ""))
        if not _file(get_runtime_root(), "background-tasks", path.name):
            return None
        task = reads.get(("duplex", sid, work), lambda: tasks._load_one(path))
        if not task or not task.detached or task.command_preview in ("run_desk", "run_swarm"):
            return None
        if ticket and task.attempt_id != ticket["attempt"]:
            return None
        state = ticket["state"] if ticket else task.status
        state = {"error": "failed", "timeout": "failed", "outcome_unknown": "interrupted"}.get(state, state)
        if state != row["kind"] or row["id"] != identity("duplex", key, work, state):
            return None
        return href
    return None


def result(event):
    """Recheck the exact event's current result before opening it.

    Args:
        event: Opaque journal event identifier, never a caller-supplied path.

    Returns:
        An internal Web route, or None for unbound, revoked or missing results.
    """
    with _db() as db:
        row = db.execute("SELECT * FROM notification_events WHERE id=?", (event,)).fetchone()
    if row is None:
        return None
    with ExitStack() as stack:
        reads = _Reads(stack)
        return reads.get(("result", row["id"]), lambda: _href(row, reads))


def availability(feed):
    """Add only availability to a Web feed, leaving CLI and Agent reads unchanged.

    Args:
        feed: Bounded public notification snapshot.

    Returns:
        The snapshot with a boolean on each item; private references stay local.
    """
    keys = [item["id"] for item in feed["items"]]
    if not keys:
        return feed
    with _db() as db:
        rows = {row["id"]: row for row in db.execute(
            f"SELECT * FROM notification_events WHERE id IN ({','.join('?' for _ in keys)})", keys,
        )}
    with ExitStack() as stack:
        reads = _Reads(stack)
        for item in feed["items"]:
            row = rows.get(item["id"])
            href = reads.get(("result", item["id"]), lambda: _href(row, reads)) if row else None
            item["result_available"] = href is not None
            task = href and (href.startswith("/scheduled?job=") or item["kind"] == "review")
            kind = "account" if item["source"] in ("paper", "shadow") else "task" if task else "result"
            item["result_type"] = kind if href else None
    return feed
