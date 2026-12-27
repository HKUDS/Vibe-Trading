"""Local, explicitly declared preferences for the synthetic demo/core portfolio."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3

from .portfolio_limits import _utc

KINDS = ("max_symbol_pct", "max_strategy_pct", "min_cash_pct", "min_invested_pct")


def _label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value):
        raise ValueError("expected a short source or identity code")


def initialize(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    with closing(sqlite3.connect(root / "preferences.sqlite")) as db:
        db.executescript("""
        CREATE TABLE profiles(trader TEXT PRIMARY KEY, revision INTEGER NOT NULL, last_at TEXT NOT NULL);
        CREATE TABLE versions(trader TEXT, revision INTEGER, entry TEXT NOT NULL, kind TEXT NOT NULL,
            pct INTEGER NOT NULL, source TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(trader,revision));
        """)


def _connect(root):
    db = sqlite3.connect((root / "preferences.sqlite").resolve().as_uri() + "?mode=rw", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA secure_delete=ON")
    return db


def _validate(kind, pct, source, at):
    _utc(at)
    _label(source)
    if kind not in KINDS or type(pct) is not int or not 0 <= pct <= 100:
        raise ValueError("expected a supported preference and whole percentage from 0 to 100")


def change(root, trader, action, *, revision, at, entry=None, kind=None, pct=None, source=None):
    """Serialize edits and reject stale writers. Erasure also removes superseded versions."""
    _label(trader)
    _utc(at)
    if action not in ("add", "correct", "clear", "clear-all"):
        raise ValueError("unknown operation")
    if action != "clear-all":
        _label(entry)
    elif entry is not None:
        raise ValueError("unexpected entry")
    if action in ("add", "correct"):
        _validate(kind, pct, source, at)
    elif any(v is not None for v in (kind, pct, source)):
        raise ValueError("unexpected preference on erasure")
    with closing(_connect(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        head = db.execute("SELECT revision,last_at FROM profiles WHERE trader=?", (trader,)).fetchone()
        if type(revision) is not int or revision != (head["revision"] if head else 0):
            raise ValueError("stale revision")
        if head and at < head["last_at"]:
            raise ValueError("edit predates the latest change")
        current = db.execute(
            "SELECT kind FROM versions WHERE trader=? AND entry=? ORDER BY revision DESC LIMIT 1",
            (trader, entry),
        ).fetchone()
        if action == "add" and current:
            raise ValueError("already recorded, use correct")
        if action in ("correct", "clear") and not current:
            raise ValueError("unknown entry")
        if action == "correct" and kind != current["kind"]:
            raise ValueError("clear before changing the preference type")
        if action == "clear-all":
            db.execute("DELETE FROM versions WHERE trader=?", (trader,))
        elif action == "clear":
            db.execute("DELETE FROM versions WHERE trader=? AND entry=?", (trader, entry))
        else:
            db.execute(
                "INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                (trader, revision + 1, entry, kind, pct, source, at),
            )
        db.execute("INSERT OR REPLACE INTO profiles VALUES(?,?,?)", (trader, revision + 1, at))
        return revision + 1


def read(root, trader, *, as_of=None):
    """Historical reads contain only surviving entries known at the requested second."""
    _label(trader)
    if as_of is not None:
        _utc(as_of)
    with closing(_connect(root)) as db, db:
        db.execute("BEGIN")
        head = db.execute("SELECT revision FROM profiles WHERE trader=?", (trader,)).fetchone()
        rows = db.execute(
            """SELECT revision,entry,kind,pct,source,at FROM versions
            WHERE trader=? AND (? IS NULL OR at<=?) ORDER BY revision""",
            (trader, as_of, as_of),
        )
        entries = {}
        for r in rows:
            _label(r["entry"])
            _validate(r["kind"], r["pct"], r["source"], r["at"])
            entries[r["entry"]] = dict(r)
        result = dict(trader=trader, entries=list(entries.values()))
        if as_of is None:
            result["revision"] = head["revision"] if head else 0
        return result
