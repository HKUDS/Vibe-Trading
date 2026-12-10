"""Rebuildable SQLite index over the project files.

Files are the source of truth; this index only answers "which project holds
this run / note / idea" and text search without walking every file. Every
store write updates it, and :meth:`ProjectIndex.rebuild` recreates it from
the files at any time, so deleting ``index.db`` loses nothing.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY, name TEXT NOT NULL, question TEXT NOT NULL,
    status TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ideas (
    idea_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
    title TEXT NOT NULL, universe TEXT NOT NULL, stage TEXT NOT NULL,
    lifecycle TEXT, text TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    note_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, subject TEXT NOT NULL,
    universe TEXT NOT NULL, latest_revision INTEGER NOT NULL, idea_id TEXT,
    goal_id TEXT, session_id TEXT, run_id TEXT, content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS edges (
    edge_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
    src TEXT NOT NULL, dst TEXT NOT NULL, run_root TEXT, run_path TEXT,
    stale INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ideas_project ON ideas(project_id);
CREATE INDEX IF NOT EXISTS idx_notes_project ON notes(project_id);
CREATE INDEX IF NOT EXISTS idx_edges_run ON edges(run_root, run_path);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
"""


class ProjectIndex:
    """SQLite index at ``projects/index.db``."""

    def __init__(self, path: Path) -> None:
        """Open (and create) the index.

        Args:
            path: Database file.
        """
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        """Close the connection."""
        with self._lock:
            self._conn.close()

    def _write(self, sql: str, params: tuple[Any, ...]) -> None:
        with self._lock, self._conn:
            self._conn.execute(sql, params)

    def put_project(self, project: Any) -> None:
        """Insert or replace one project row.

        Args:
            project: The project.
        """
        self._write(
            "INSERT OR REPLACE INTO projects VALUES (?, ?, ?, ?, ?)",
            (project.project_id, project.name, project.question, project.status, project.updated_at),
        )

    def put_idea(self, idea: Any) -> None:
        """Insert or replace one idea row.

        Args:
            idea: The idea.
        """
        text = " ".join([idea.title, idea.thesis, idea.universe, idea.signal_definition, " ".join(idea.instruments)])
        self._write(
            "INSERT OR REPLACE INTO ideas VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (idea.idea_id, idea.project_id, idea.kind, idea.title, idea.universe, idea.stage,
             idea.lifecycle, text, idea.updated_at),
        )

    def put_note(self, revision: Any) -> None:
        """Insert or replace one latest-revision row.

        Args:
            revision: The note's latest revision.
        """
        self._write(
            "INSERT OR REPLACE INTO notes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (revision.note_id, revision.project_id, revision.subject, revision.universe,
             revision.revision_number, revision.idea_id, revision.goal_id, revision.session_id,
             revision.run_id, revision.content, revision.created_at),
        )

    def put_edge(self, project_id: str, edge: Any) -> None:
        """Insert or replace one edge row.

        Args:
            project_id: Project holding the edge.
            edge: The edge.
        """
        dst = edge.dst
        run_root = run_path = None
        if isinstance(dst, dict):
            run_root, run_path = str(dst.get("root")), str(dst.get("path"))
            dst_text = json.dumps(dst, sort_keys=True)
        else:
            dst_text = str(dst)
        self._write(
            "INSERT OR REPLACE INTO edges VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (edge.edge_id, project_id, edge.kind, edge.src, dst_text, run_root, run_path, int(edge.stale)),
        )

    def clear(self) -> None:
        """Delete every row."""
        with self._lock, self._conn:
            for table in ("projects", "ideas", "notes", "edges"):
                self._conn.execute(f"DELETE FROM {table}")

    def projects_for_run(self, root: str, path: str) -> list[str]:
        """Return the projects holding a live edge to this run.

        Args:
            root: Run-root kind.
            path: Path relative to that root.

        Returns:
            Project ids, sorted.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT project_id FROM edges WHERE run_root = ? AND run_path = ? AND stale = 0 ORDER BY project_id",
                (root, path),
            ).fetchall()
        return [row["project_id"] for row in rows]

    def search(self, table: str, *, query: str = "", filters: dict[str, Any] | None = None, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        """Search one table by query terms and exact-match filters.

        Args:
            table: ``projects``, ``ideas`` or ``notes``.
            query: Whitespace-separated terms; each must occur in one of the table's text columns.
            filters: Column → value; empty values are ignored.
            limit: Maximum rows.
            offset: Rows to skip.

        Returns:
            Matching rows as dicts, newest first.

        Raises:
            ValueError: For an unknown table or filter column.
        """
        text_columns = {
            "projects": ("name", "question"),
            "ideas": ("title", "text"),
            "notes": ("subject", "universe", "content"),
        }
        order = {"projects": "updated_at", "ideas": "updated_at", "notes": "created_at"}
        if table not in text_columns:
            raise ValueError(f"unknown index table: {table}")
        with self._lock:
            columns = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            clauses: list[str] = []
            params: list[Any] = []
            # Every whitespace-separated term must appear in some text column, in any order:
            # a model writes "dividend rate cut" for a note titled "Dividend stocks in rate cuts"
            # (live eval 2026-12-10), which one phrase substring never matched. A CJK run
            # without spaces stays one term.
            for term in query.split():
                needle = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                clauses.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in text_columns[table]) + ")")
                params.extend([needle] * len(text_columns[table]))
            for column, value in (filters or {}).items():
                if value in (None, ""):
                    continue
                if column not in columns:
                    raise ValueError(f"unknown filter for {table}: {column}")
                clauses.append(f"{column} = ?")
                params.append(value)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"SELECT * FROM {table} {where} ORDER BY {order[table]} DESC LIMIT ? OFFSET ?",
                (*params, int(limit), int(offset)),
            ).fetchall()
        return [dict(row) for row in rows]
