"""Replay committed results without running an agent or modifying a session."""

from contextlib import closing
from datetime import datetime
import json
import logging
import sqlite3

from src.config.paths import get_runtime_root, get_swarm_runs_dir
from src.notifications.contracts import record
from src.scheduling.inbox import _db, _owner_action, _saved_rule, _ticket_signal

log = logging.getLogger(__name__)


def _import(path):
    if not path.is_file() or path.is_symlink():
        return
    with closing(sqlite3.connect(path)) as source:
        if not source.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_events'"
        ).fetchone():
            return
        events = source.execute("""SELECT id,source,resource,kind,occurred,detail FROM notification_events
                                WHERE processed=0 ORDER BY occurred LIMIT 200""").fetchall()
        if not events:
            return
        # Commit the destination first. Retrying after either commit is safe.
        with _db(True) as db:
            db.executemany(
                """INSERT INTO notification_events(id,source,resource,kind,occurred,detail)
                              VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                events,
            )
        with source:
            source.executemany("UPDATE notification_events SET processed=1 WHERE id=?", [(r[0],) for r in events])
        return len(events) == 200


class Results:
    """A per-host cache of file versions. All durable deduplication lives in SQLite."""

    def __init__(self):
        self.seen = {}
        self.errors = set()
        self.backlog = False

    def collect(self):
        """Collect bounded database batches and changed file-backed outcomes."""
        root = get_runtime_root()
        self.errors.clear()
        self.backlog = False
        for name, collect in (
            ("paper", lambda: _import(root / "paper/paper.db")),
            ("scheduled", lambda: _import(root / "scheduled_research/scheduled_research_jobs.db")),
            ("desk", self._desk),
            ("duplex", self._duplex),
        ):
            try:
                if collect():
                    self.backlog = True
            except (OSError, sqlite3.Error, ValueError):
                self.errors.add(name)
                log.warning("Notification source unavailable: %s", name)

    def _desk(self):
        root = get_swarm_runs_dir()
        if not root.exists():
            return
        from src.run_store.store import SwarmStore

        store = SwarmStore(root)
        for path in root.glob("*/run.json"):
            if path.is_symlink() or path.parent.is_symlink():
                continue
            stamp = path.stat().st_mtime_ns
            if self.seen.get(path) == stamp:
                continue
            try:
                run = store.load_run(path.parent.name)
                if run and run.kind == "desk" and run.id == path.parent.name and run.completed_at:
                    state = run.status.value
                    if state in ("completed", "failed"):
                        if state == "completed" and run.report_is_partial:
                            state = "partial"
                        with _db(True) as db:
                            record(
                                db,
                                "desk",
                                run.id,
                                "final",
                                state,
                                at=datetime.fromisoformat(run.completed_at).timestamp(),
                            )
                self.seen[path] = stamp
            except (OSError, ValueError):
                self.errors.add("desk")

    def _duplex(self):
        from src.tools.background_store import BackgroundTaskStore

        root = get_runtime_root()
        tasks = BackgroundTaskStore(root)
        if tasks.degraded:
            self.errors.add("duplex")
        for path in (root / "background-tasks").glob("*.json"):
            stamp = path.stat().st_mtime_ns
            if self.seen.get(path) == stamp:
                continue
            task = tasks._load_one(path)
            if task is None:
                self.errors.add("duplex")
                continue
            if (
                task.detached
                and task.owner_id.startswith("session:")
                and task.command_preview not in ("run_desk", "run_swarm")
            ):
                with _db(True) as db:
                    delegated = db.execute(
                        """SELECT state,updated,id FROM tickets WHERE kind GLOB 'chat_*'
                        AND json_extract(payload,'$.work_id')=? AND session=? AND attempt=?""",
                        (task.task_id, task.owner_id[8:], task.attempt_id),
                    ).fetchone()
                    if delegated:
                        state, occurred, key = delegated
                        if state in ("queued", "running", "cancelling"):
                            continue
                    else:
                        state, occurred, key = task.status, task.ended_at or task.updated_at, task.task_id
                    if state in ("error", "timeout"):
                        state = "failed"
                    if state == "outcome_unknown":
                        state = "interrupted"
                    if state in ("completed", "failed", "interrupted"):
                        record(db, "duplex", key, task.task_id, state, at=occurred, session=task.owner_id[8:])
            self.seen[path] = stamp


def current(row, *, local_history=False):
    """Check revocable sources without touching a broker or model.

    Args:
        row: Joined notification and delivery.
        local_history: Allow the owner to reopen a completed price study after pause.

    Returns:
        Whether this outcome is authorized for the requested use.
    """
    source, key = row["source"], row["resource"]
    if source == "inbox":
        with _db() as db:
            task = db.execute(
                """SELECT t.state,t.rule,t.tries,t.kind,t.symbol,t.event,p.enabled,p.spec,s.body FROM tickets t
                              LEFT JOIN signals s ON t.event=s.id
                              LEFT JOIN policies p ON p.id=t.rule WHERE t.id=?""",
                (key,),
            ).fetchone()
        attempt = json.loads(row["detail"]).get("attempt")
        if not task or task["state"] != row["kind"] or (attempt is not None and task["tries"] != attempt):
            return False
        # Older portfolio follow-ups may lack a rule link. The owner
        # check below distinguishes them from unrelated manual tickets.
        if task["rule"] and not task["enabled"]:
            # A pause always stops outbound delivery. Historical local price
            # results remain visible to the owner in the task inbox.
            if not (local_history and task["state"] == "completed" and task["enabled"] == 0
                    and task["kind"] in ("research", "backtest") and task["body"]):
                return False
            try:
                rule = _saved_rule(task["spec"])
            except ValueError:
                return False
            event = _ticket_signal(task)
            if not (event and rule.source == event["source"] == "local"
                    and rule.topic == event["topic"] and rule.topic in ("close_return_pct", "return_pct", "drawdown_pct")
                    and rule.symbol == event["symbol"] == task["symbol"] and rule.kind == task["kind"]):
                return False
        # Portfolio scope can change independently of the rule. Reuse the
        # inbox check outside its transaction and release the lock before I/O.
        try:
            with _owner_action(key):
                return True
        except ValueError:
            return False
    if source in ("paper", "shadow"):
        path = get_runtime_root() / "paper/paper.db"
        if not path.is_file():
            return False
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return bool(
                db.execute(
                    """SELECT 1 FROM accounts a LEFT JOIN shadow_links s ON s.account_id=a.id
                                     WHERE a.id=? AND s.ended IS NULL AND NOT a.hidden""",
                    (key,),
                ).fetchone()
            )
    if source == "desk":
        return (get_swarm_runs_dir() / key / "run.json").is_file()
    if source == "duplex":
        from src.config.paths import get_sessions_dir

        root = get_sessions_dir()
        path = root / json.loads(row["detail"])["session"]
        return path.parent == root and not path.is_symlink() and path.is_dir()
    return True
