"""Shared SQLite connection setup for first use by independent workers."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time


@contextmanager
def open_queue(path: Path, schema: str, version: int):
    """Open a queue, installing its idempotent schema atomically if needed.

    Args:
        path: Private SQLite file in an existing runtime directory.
        schema: Trusted CREATE IF NOT EXISTS statements.
        version: Schema version to record after every statement succeeds.

    Yields:
        A connection with named rows and transaction handling.
    """
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    timeout = 5
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        db.row_factory = sqlite3.Row
        deadline = time.monotonic() + timeout
        while True:
            try:
                if db.execute("PRAGMA user_version").fetchone()[0] >= version:
                    break
                # Switching journal modes may report SQLITE_BUSY immediately
                # while another process upgrades the same file to WAL.
                db.execute("PRAGMA journal_mode=WAL").fetchone()
                db.executescript(f"BEGIN IMMEDIATE;\n{schema}\nPRAGMA user_version={version}; COMMIT;")
                break
            except sqlite3.OperationalError as exc:
                db.rollback()
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        with db:
            yield db
