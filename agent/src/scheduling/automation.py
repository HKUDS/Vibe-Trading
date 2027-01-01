"""Local automation queue. Domain files remain authoritative for business progress."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
import hashlib
import json
import logging
import os
import sqlite3
from uuid import uuid4

from src.config.accessor import get_env_config
from src.config.paths import get_projects_dir, get_runtime_root
from src.scheduling._queue_db import open_queue
from src.scheduling.kernel import SchedulerKernel

log = logging.getLogger(__name__)
HEARTBEAT = 30
LEASE = HEARTBEAT * 4
BATCH = 32
_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, kind TEXT, label TEXT, enabled INTEGER, ai INTEGER DEFAULT 0,
 due REAL, queued INTEGER DEFAULT 0, owner TEXT, expires REAL, details TEXT, present INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS ready ON tasks(present,enabled,due);
CREATE TABLE IF NOT EXISTS runs(
 seq INTEGER PRIMARY KEY, id TEXT, started REAL, ended REAL, outcome TEXT, reason TEXT,
 calls INTEGER, tokens INTEGER);
CREATE INDEX IF NOT EXISTS history ON runs(id,seq DESC);
CREATE TABLE IF NOT EXISTS hosts(id TEXT PRIMARY KEY, mode TEXT, seen REAL, paper INTEGER);
CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY, stamp TEXT);
"""


def _now():
    return datetime.now(UTC).timestamp()


def enabled():
    """Return whether this host accepts automatic work, respecting explicit opt-out."""
    from src.scheduled_research.executor import scheduler_enabled_from_env

    return scheduler_enabled_from_env()


def _paper_allowed():
    return get_env_config().agent_tuning.vibe_trading_paper_auto_settle


@contextmanager
def _db():
    folder = get_runtime_root() / "scheduled_research"
    folder.mkdir(parents=True, exist_ok=True)
    with open_queue(folder / "automation.db", _SCHEMA, 1) as db:
        yield db


def _paper_rows(now):
    path = get_runtime_root() / "paper/paper.db"
    if not path.exists():
        return
    # A fresh workspace has no ledger. Avoid loading exchange calendars
    # and pandas on its first scheduler tick.
    from src.paper import daily
    from src.paper.ledger import Ledger

    with Ledger.open(path) as ledger:
        db = ledger.connection
        rows = db.execute("""SELECT a.*, t.enabled, s.source_id, r.report
            FROM accounts a LEFT JOIN tracking_defaults t ON t.account_id=a.id
            LEFT JOIN shadow_links s ON s.account_id=a.id
            LEFT JOIN daily_reports r ON r.account_id=a.id WHERE s.ended IS NULL""")
        times = {}
        for a in rows:
            report = json.loads(a["report"] or "{}")
            key = "paper:" + a["id"]
            active = a["enabled"] if a["enabled"] is not None else int(daily.enabled())
            cursor = datetime.fromisoformat(a["cursor_utc"])
            try:
                if report.get("status") in ("incident", "pending", "catching_up"):
                    due = datetime.fromisoformat(report["checked"]) + daily._INTERVAL
                else:
                    # Reuse exchange calendars across cash accounts with the same cursor.
                    group = (a["base_currency"], cursor, tuple(sorted(daily._markets(ledger, a))))
                    if group not in times:
                        times[group] = daily.next_close(ledger, a, cursor)
                    due = times[group]
            except (ValueError, KeyError, TypeError):
                due = now
            yield key, "shadow" if a["source_id"] else "paper", a["label"], active, due.timestamp(), report


def _memory_rows(now):
    from src.memory.store import MemoryStore, settings
    from src.memory.theses import add_months, list_theses

    root = get_runtime_root() / "memory"
    if not (root / "theses").exists():
        return
    for thesis in list_theses(MemoryStore(root)):
        if thesis.status != "open" or not thesis.entry_price:
            continue
        dates = {f"{m}M": add_months(thesis.opened_at, m) for m in settings()["review_horizon_months"]}
        remaining = [day for label, day in dates.items() if label not in thesis.reviewed()]
        due = datetime.combine(min(remaining), time(22, 30), UTC).timestamp() if remaining else None
        details = dict(horizons={k: v.isoformat() for k, v in dates.items()}, reviews=thesis.reviews)
        yield "thesis:" + thesis.symbol, "thesis", thesis.symbol, int(thesis.auto_review), due, details


def _stamp(path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except FileNotFoundError:
        return None


def _sync(db, now):
    root = get_runtime_root()
    path = root / "paper/paper.db"
    folder = root / "memory/theses"
    stamps = dict(db.execute("SELECT * FROM sources"))
    for name, load, stamp in (
        ("paper", _paper_rows, str((_stamp(path), _stamp(path.with_name("paper.db-wal"))))),
        ("thesis", _memory_rows, str((_stamp(folder), sorted(_stamp(p) for p in folder.glob("*.md"))))),
    ):
        if stamps.get(name) == stamp:
            continue
        try:
            rows = list(load(now))
        except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
            # A broken ledger must not stall reviews, or vice versa.
            log.warning("Cannot refresh %s automation source (%s)", name, type(exc).__name__)
            with db:
                db.execute("UPDATE tasks SET present=0 WHERE id LIKE ?", (name + ":%",))
                db.execute("DELETE FROM sources WHERE name=?", (name,))
            continue
        with db:
            db.execute("UPDATE tasks SET present=0 WHERE id LIKE ?", (name + ":%",))
            db.executemany(
                """INSERT INTO tasks(id,kind,label,enabled,due,details) VALUES(?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET present=1, kind=excluded.kind, label=excluded.label,
                due=CASE WHEN tasks.details=excluded.details AND tasks.due>? AND excluded.due<=?
                    THEN tasks.due ELSE excluded.due END, details=excluded.details""",
                [(*r[:-1], json.dumps(r[-1]), now.timestamp(), now.timestamp()) for r in rows],
            )
            db.execute("INSERT OR REPLACE INTO sources VALUES (?,?)", (name, stamp))


def snapshot(task_id=None, *, offset=0, limit=-1):
    """Read business progress independently from host liveness.

    Args:
        task_id: Optional exact automation key.
        offset: Number of matching tasks to skip.
        limit: Page size or -1 for all tasks.

    Returns:
        Tasks with UTC epoch seconds and last observed worker state.
    """
    now = _now()
    with _db() as db:
        _sync(db, datetime.fromtimestamp(now, UTC))
        hosts = [
            dict(r)
            for r in db.execute(
                "SELECT mode,seen,paper FROM hosts WHERE seen>? ORDER BY mode DESC,seen DESC", (now - HEARTBEAT * 2,)
            )
        ]
        tasks = []
        total = db.execute(
            "SELECT COUNT(*) FROM tasks WHERE present AND (? IS NULL OR id=?)", (task_id, task_id)
        ).fetchone()[0]
        for row in db.execute(
            """SELECT id,kind,label,enabled,ai,due,queued,details,expires
            FROM tasks WHERE present AND (? IS NULL OR id=?) ORDER BY
            (enabled AND (json_extract(details,'$.reason') IS NOT NULL OR due<?)) DESC,
            enabled DESC, due IS NULL, due, id LIMIT ? OFFSET ?""",
            (task_id, task_id, now - 60, limit, offset),
        ):
            task = dict(row)
            task["details"] = json.loads(task["details"])
            task["running"] = (task.pop("expires") or 0) > now
            task["host"] = next((h["mode"] for h in hosts if h["paper"] or task["kind"] == "thesis"), None)
            task["history"] = [
                dict(r) for r in db.execute("SELECT * FROM runs WHERE id=? ORDER BY seq DESC LIMIT 5", (row["id"],))
            ]
            tasks.append(task)
    return dict(hosts=hosts, tasks=tasks, total=total, allowed=enabled(), paper_allowed=_paper_allowed())


def _task_revision(task):
    # Host heartbeats, due time and run history may change during review.
    fields = ("id", "kind", "label", "enabled", "ai", "details")
    data = json.dumps([task[k] for k in fields], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def change_research(store, key, action, *, expected_revision=None):
    """Pause or resume a user-authored research task.

    Args:
        store: Research job store.
        key: User job ID.
        action: Pause, resume or retry.
        expected_revision: Stored job reviewed by the user.

    Returns:
        Updated job.

    Raises:
        ValueError: Protected, missing or active task.
    """
    from src.notifications.briefings import active as active_briefing
    from src.scheduled_research.models import JobStatus
    from src.scheduled_research.store import _job_revision
    from src.scheduling.system_jobs import is_safe_job_id
    from src.scheduling.triggers import next_due

    job = store.get(key)
    if (
        not job or job.id != key
        or not is_safe_job_id(key)
        or job.source_type == "system"
        or job.executor_kind != "prompt"
        or action not in ("pause", "resume", "retry")
    ):
        raise ValueError("invalid_action")
    if expected_revision is not None and expected_revision != _job_revision(job):
        raise ValueError("Task changed. Request a new proposal.")
    if (
        job.status in (JobStatus.RUNNING, JobStatus.EXPIRED, JobStatus.CANCELLED)
        or active_briefing(job)
    ):
        raise ValueError("inactive_or_busy")
    now = int(_now() * 1000)
    job.paused = action == "pause"
    if not job.paused:
        job.status = JobStatus.PENDING
        job.consecutive_failures = 0
        job.last_error = job.failure_kind = None
        job.next_run_at = now if action == "retry" else next_due(job.schedule, now, job.timezone)
    if not store.update_current(job):
        raise ValueError("inactive_or_busy")
    return job


def control(key, action, *, expected_revision=None):
    """Persist a user action without waiting for market data.

    Args:
        key: Automation key.
        action: Pause, resume, request one check, or change diagnosis consent.
        expected_revision: Optional reviewed task version.

    Raises:
        ValueError: Unknown target, unsupported action or unavailable worker.
    """
    if not key.startswith(("paper:", "thesis:")):
        from src.scheduled_research.service import default_store

        change_research(default_store(), key, action, expected_revision=expected_revision)
        return
    items = snapshot(key)["tasks"]
    if not items:
        raise ValueError("unknown_task")
    item = items[0]
    changes = {
        "pause": "enabled=0,queued=0",
        "resume": "enabled=1",
        "check": "queued=1",
        "ai_on": "ai=1",
        "ai_off": "ai=0",
    }
    if action not in changes or (action.startswith("ai_") and item["kind"] == "thesis"):
        raise ValueError("invalid_action")
    if action == "check" and not item["host"]:
        raise ValueError("offline")
    with _db() as db:
        if expected_revision is not None:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id=? AND present", (key,)).fetchone()
            if not row or _task_revision(dict(row, details=json.loads(row["details"]))) != expected_revision:
                raise ValueError("Task changed. Request a new proposal.")
        condition = " AND (owner IS NULL OR expires<=?)" if action == "check" else ""
        db.execute(
            "UPDATE tasks SET " + changes[action] + " WHERE id=? AND present" + condition,
            (key, _now()) if condition else (key,),
        )
    if _local:
        _local.kernel.request_wake()


def _claim(owner, kind, now):
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            """SELECT * FROM tasks WHERE present AND (queued OR (enabled AND due<=?))
             AND (expires IS NULL OR expires<=?) AND (kind='thesis')=?
             ORDER BY queued DESC,due LIMIT ?""",
            (now, now, kind == "thesis", BATCH),
        ).fetchall()
        for r in rows:
            db.execute("UPDATE tasks SET owner=?,expires=? WHERE id=?", (owner, now + LEASE, r["id"]))
        return rows


def _execute(kind, rows, now):
    if kind == "paper":
        from src.paper import daily

        ids = [r["id"].split(":", 1)[1] for r in rows]
        ai = {aid for aid, r in zip(ids, rows) if r["ai"]}
        result = daily.run_daily(selected=ids, now=now, diagnose=daily._diagnose if ai else None, ai_ids=ai)
        if result.get("status") == "busy":
            return {r["id"]: ("waiting", "busy") for r in rows}
        return {}
    from src.memory.store import MemoryStore
    from src.memory.theses import get_thesis, review_theses

    store = MemoryStore(get_runtime_root() / "memory")
    outcomes = {}
    for row in rows:
        try:
            symbol = row["label"]
            today = (now - timedelta(hours=22, minutes=30)).date()
            written = review_theses(store, symbol, today=today)
            remaining = get_thesis(store, symbol).due(today)
            outcomes[row["id"]] = (
                ("partial" if written else "pending", "missing_close")
                if remaining
                else ("settled" if written else "no_change", None)
            )
        except Exception:
            outcomes[row["id"]] = ("failed", "review_failed")
    return outcomes


def _work(owner, kind):
    now = datetime.now(UTC)
    rows = _claim(owner, kind, now.timestamp())
    if not rows:
        return
    try:
        results = _execute(kind, rows, now)
    except Exception:
        log.exception("Automation batch failed")
        results = {r["id"]: ("failed", "execution_error") for r in rows}
    end = _now()
    with _db() as db:
        _sync(db, datetime.fromtimestamp(end, UTC))
        db.execute("BEGIN IMMEDIATE")
        for row in rows:
            key = row["id"]
            current = db.execute("SELECT * FROM tasks WHERE id=? AND owner=?", (key, owner)).fetchone()
            if not current:
                continue
            report = json.loads(current["details"])
            old = json.loads(row["details"])
            outcome, reason = results.get(key, (report.get("status", "no_change"), report.get("reason")))
            if key not in results and old == report and outcome == "settled":
                outcome = "no_change"
            due = current["due"]
            if (
                due is not None
                and due <= end
                and outcome in ("failed", "pending", "partial", "waiting", "incident", "no_change")
            ):
                due = end + 900
            db.execute("UPDATE tasks SET owner=NULL,expires=NULL,queued=0,due=? WHERE id=?", (due, key))
            calls = report.get("calls", 0) - old.get("calls", 0)
            tokens = None if report.get("tokens") is None else report["tokens"] - (old.get("tokens") or 0)
            db.execute(
                "INSERT INTO runs(id,started,ended,outcome,reason,calls,tokens) VALUES (?,?,?,?,?,?,?)",
                (key, now.timestamp(), end, outcome, reason, calls, tokens),
            )
            db.execute(
                "DELETE FROM runs WHERE id=? AND seq NOT IN (SELECT seq FROM runs WHERE id=? ORDER BY seq DESC LIMIT 100)",
                (key, key),
            )


def _review_projects():
    # A new workspace cannot have confirmed schedules. Check every review,
    # including after a user creates the first project while the API runs.
    try:
        get_projects_dir().stat()
    except FileNotFoundError:
        return
    from src.projects.cadence import tick

    tick()


class Worker:
    """One bounded lane per domain, with durable claims and independent renewal."""

    def __init__(self, mode):
        self.mode = mode
        self.owner = f"{os.getpid()}-{uuid4().hex}"
        self.active = {}
        self.next_review = 0.0
        self.delay = HEARTBEAT
        self.kernel = SchedulerKernel(
            on_tick=self._tick, sleep_hint_fn=lambda _: int(self.delay * 1000), task_name="automation"
        )

    def _plan(self):
        now = _now()
        with _db() as db:
            with db:
                db.execute("DELETE FROM hosts WHERE seen<?", (now - LEASE,))
                db.execute(
                    "INSERT OR REPLACE INTO hosts VALUES(?,?,?,?)", (self.owner, self.mode, now, int(_paper_allowed()))
                )
                db.execute("UPDATE tasks SET expires=? WHERE owner=?", (now + LEASE, self.owner))
            _sync(db, datetime.fromtimestamp(now, UTC))
            return dict(
                db.execute(
                    """SELECT CASE WHEN kind='thesis' THEN 'thesis' ELSE 'paper' END AS lane,
                min(CASE WHEN expires>? THEN expires WHEN queued THEN 0 ELSE due END)
                FROM tasks WHERE present AND (enabled OR queued) GROUP BY lane""",
                    (now,),
                )
            )

    async def _tick(self, _):
        self.delay = HEARTBEAT
        if self.next_review <= _now() and enabled():
            self.next_review = _now() + 60
            try:
                await asyncio.to_thread(_review_projects)
            except Exception:
                log.exception("Unable to check confirmed research schedules")
        for kind, due in (await asyncio.to_thread(self._plan)).items():
            if due is None or kind in self.active or (kind == "paper" and not _paper_allowed()):
                continue
            if due > _now():
                self.delay = min(self.delay, max(0.1, due - _now()))
                continue
            task = asyncio.create_task(asyncio.to_thread(_work, self.owner, kind))
            self.active[kind] = task
            task.add_done_callback(lambda done, lane=kind: self._done(lane, done))

    def _done(self, lane, done):
        self.active.pop(lane, None)
        if not done.cancelled() and done.exception():
            log.error("Automation lane failed", exc_info=done.exception())
            with _db() as db:
                db.execute(
                    "UPDATE tasks SET owner=NULL,expires=NULL,queued=0,due=? WHERE owner=? AND (kind='thesis')=?",
                    (_now() + 900, self.owner, lane == "thesis"),
                )
        else:
            self.kernel.request_wake()

    async def stop(self):
        """Drain acquired work before releasing host liveness."""
        await self.kernel.stop()
        # A synchronous market call can outlive the API grace period. Do
        # not give its claim to another process before the lease expires.
        if self.active:
            await asyncio.wait(tuple(self.active.values()), timeout=5)
        with _db() as db:
            db.execute("DELETE FROM hosts WHERE id=?", (self.owner,))


_local = None


def start(mode="api"):
    """Start this process's worker unless explicitly disabled.

    Args:
        mode: Host type displayed to users.
    """
    global _local
    if enabled() and not _local:
        _local = Worker(mode)
        _local.kernel.start()


async def stop():
    """Stop this process's worker if present."""
    global _local
    if _local:
        await _local.stop()
        _local = None


async def _serve():
    import signal

    if not enabled():
        raise ValueError("VIBE_TRADING_ENABLE_SCHEDULER is disabled")
    event = asyncio.Event()
    if os.name != "nt":
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, event.set)
    start("worker")
    try:
        await event.wait()
    finally:
        await stop()


def cli(operation, key):
    """Execute one automation CLI command.

    Args:
        operation: Requested verb.
        key: Optional task ID.

    Returns:
        Process exit code.
    """
    try:
        if operation == "worker":
            asyncio.run(_serve())
            return 0
        if key and not key.startswith(("paper:", "thesis:")):
            from src.scheduled_research.service import default_store, public_job

            store = default_store()
            job = store.get(key) if operation == "status" else change_research(store, key, operation)
            if not job:
                raise ValueError("unknown_job")
            print(json.dumps(public_job(job), ensure_ascii=False, indent=2))
            return 0
        if operation != "status":
            if not key:
                raise ValueError("task key required")
            control(key, operation)
        result = snapshot(key)
        if not key:
            from src.scheduled_research.service import default_store, public_job

            result["research"] = [
                public_job(job) for job in default_store().list_jobs(limit=200) if job.executor_kind == "prompt"
            ]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
