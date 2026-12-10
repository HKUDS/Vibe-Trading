"""Writers for the on-disk formats the project store replaced (#2518).

The packages that wrote them are deleted; the importer still reads what they
left. These helpers write the same tables and JSON, with the same id and hash
rules, so the importer tests run against real old files. Schemas copied
from the last commit that had the writers (e29aa87d6).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.projects.sdm_models import Artifact, BenchResult, DecaySnapshot


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


_SDM_DDL = """
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, source_paper TEXT,
    source_url TEXT, formula_latex TEXT, theme TEXT, columns_required TEXT,
    decay_horizon INTEGER DEFAULT 20, signal_definition TEXT, entry_rules TEXT,
    exit_rules TEXT, position_sizing TEXT, universe TEXT NOT NULL, signal_engine_path TEXT,
    run_dir TEXT, hypothesis_id TEXT, derived_from TEXT, status TEXT NOT NULL DEFAULT 'created',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, disabled_at TEXT, disabled_reason TEXT,
    developer TEXT, owner TEXT, validator TEXT, approver TEXT, model_version TEXT,
    artifact_version TEXT, model_tier TEXT, intended_use TEXT, limitations TEXT,
    validation_status TEXT DEFAULT 'unvalidated', validation_date TEXT,
    UNIQUE(name, universe)
);
CREATE TABLE IF NOT EXISTS bench_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, artifact_id TEXT NOT NULL, bench_type TEXT NOT NULL,
    ic_mean REAL, ic_std REAL, ir REAL, ic_positive_ratio REAL, t_stat REAL, sharpe REAL,
    annual_return REAL, max_drawdown REAL, calmar REAL, category TEXT, train_start TEXT,
    train_end TEXT, test_start TEXT, test_end TEXT, run_dir TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adaptation_bindings (artifact_id TEXT PRIMARY KEY, contract TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decay_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, artifact_id TEXT NOT NULL, rolling_ic_mean REAL,
    rolling_ir REAL, baseline_ic_mean REAL, ic_ratio REAL, decay_signal TEXT,
    consecutive_warnings INTEGER DEFAULT 0, detail TEXT, created_at TEXT NOT NULL
);
"""

_BENCH_COLUMNS = (
    "artifact_id", "bench_type", "ic_mean", "ic_std", "ir", "ic_positive_ratio", "t_stat", "sharpe",
    "annual_return", "max_drawdown", "calmar", "category", "train_start", "train_end", "test_start",
    "test_end", "run_dir",
)


class LegacySdm:
    """The old ``strategy_store.db`` (SQLite SDM store)."""

    def __init__(self, path: Path) -> None:
        """Create the database file and its tables.

        Args:
            path: Database file.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SDM_DDL)
        self.conn.execute("PRAGMA user_version=2")

    def register_artifact(self, artifact: Artifact, *, adaptation_binding: dict | None = None) -> str:
        """Insert an artifact row as the old store did.

        Args:
            artifact: Artifact; an empty id gets an ``art_`` id.
            adaptation_binding: Prepared run contract of an adapted child.

        Returns:
            The artifact id.
        """
        now = _now()
        artifact_id = artifact.id or f"art_{uuid.uuid4().hex[:12]}"
        values = {
            "id": artifact_id, "type": artifact.type.value, "name": artifact.name,
            "source_paper": artifact.source_paper, "source_url": artifact.source_url,
            "formula_latex": artifact.formula_latex, "theme": json.dumps(list(artifact.theme)),
            "columns_required": json.dumps(list(artifact.columns_required)),
            "decay_horizon": artifact.decay_horizon, "signal_definition": artifact.signal_definition,
            "entry_rules": artifact.entry_rules, "exit_rules": artifact.exit_rules,
            "position_sizing": artifact.position_sizing, "universe": artifact.universe,
            "signal_engine_path": artifact.signal_engine_path, "run_dir": artifact.run_dir,
            "hypothesis_id": artifact.hypothesis_id, "derived_from": artifact.derived_from,
            "status": artifact.status.value, "created_at": artifact.created_at or now, "updated_at": now,
            "disabled_at": artifact.disabled_at, "disabled_reason": artifact.disabled_reason,
            "developer": artifact.developer, "owner": artifact.owner, "validator": artifact.validator,
            "approver": artifact.approver, "model_version": artifact.model_version,
            "artifact_version": artifact.artifact_version,
            "model_tier": artifact.model_tier.value if artifact.model_tier else None,
            "intended_use": artifact.intended_use, "limitations": artifact.limitations,
            "validation_status": artifact.validation_status.value, "validation_date": artifact.validation_date,
        }
        with self.conn:
            self.conn.execute(f"INSERT INTO artifacts ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                              list(values.values()))
            if adaptation_binding is not None:
                self.conn.execute("INSERT INTO adaptation_bindings VALUES (?, ?)",
                                  (artifact_id, _canonical(adaptation_binding)))
        return artifact_id

    def set_columns(self, artifact_id: str, **columns: Any) -> None:
        """Overwrite columns of an artifact row (the old store's later updates).

        Args:
            artifact_id: Row id.
            **columns: Column values.
        """
        with self.conn:
            self.conn.execute(f"UPDATE artifacts SET {', '.join(f'{c} = ?' for c in columns)}, updated_at = ? "
                              "WHERE id = ?", [*columns.values(), _now(), artifact_id])

    def record_bench(self, result: BenchResult) -> int:
        """Insert a bench row; NaN and inf are stored as SQLite stores them.

        Args:
            result: Bench result.

        Returns:
            Row id.
        """
        values = {c: getattr(result, c) for c in _BENCH_COLUMNS}
        values["category"] = result.category.value if result.category else None
        values["created_at"] = result.created_at or _now()
        with self.conn:
            cursor = self.conn.execute(
                f"INSERT INTO bench_history ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                list(values.values()))
        return int(cursor.lastrowid)

    def record_decay_snapshot(self, snapshot: DecaySnapshot) -> int:
        """Insert a decay snapshot row.

        Args:
            snapshot: Snapshot.

        Returns:
            Row id.
        """
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO decay_snapshots (artifact_id, rolling_ic_mean, rolling_ir, baseline_ic_mean, ic_ratio, "
                "decay_signal, consecutive_warnings, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (snapshot.artifact_id, snapshot.rolling_ic_mean, snapshot.rolling_ir, snapshot.baseline_ic_mean,
                 snapshot.ic_ratio, snapshot.decay_signal.value if snapshot.decay_signal else None,
                 snapshot.consecutive_warnings, snapshot.detail, snapshot.created_at or _now()))
        return int(cursor.lastrowid)

    def close(self) -> None:
        """Close the connection."""
        self.conn.close()


_RA_DDL = """
CREATE TABLE IF NOT EXISTS research_artifact_revisions (
    revision_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, revision_number INTEGER NOT NULL,
    previous_revision_id TEXT, subject TEXT NOT NULL, universe TEXT NOT NULL, content TEXT NOT NULL,
    content_hash TEXT NOT NULL, provenance_hash TEXT NOT NULL, identity_hash TEXT NOT NULL UNIQUE,
    data_as_of TEXT NOT NULL, created_at TEXT NOT NULL, evidence_json TEXT NOT NULL,
    verification_status TEXT NOT NULL, completeness TEXT NOT NULL, hypothesis_id TEXT, goal_id TEXT,
    session_id TEXT, run_id TEXT, UNIQUE(artifact_id, revision_number)
);
"""

_LINKS = ("hypothesis_id", "goal_id", "session_id", "run_id")


class LegacyResearchArtifacts:
    """The old research-artifact revision database."""

    def __init__(self, path: Path) -> None:
        """Create the database file and its table.

        Args:
            path: Database file.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_RA_DDL)

    def _latest(self, artifact_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM research_artifact_revisions WHERE artifact_id = ? ORDER BY revision_number DESC LIMIT 1",
            (artifact_id,)).fetchone()

    def save(self, *, content: str, data_as_of: str, artifact_id: str | None = None, subject: str | None = None,
             universe: str | None = None, evidence: list[dict[str, Any]] | None = None,
             verification_status: str | None = None, completeness: str | None = None,
             **links: str | None) -> SimpleNamespace:
        """Append a revision with the old store's carry-forward and hash rules.

        Args:
            content: Body.
            data_as_of: Data date.
            artifact_id: Series to revise; None starts one.
            subject: Subject (new series).
            universe: Universe.
            evidence: Evidence records.
            verification_status: Verification state.
            completeness: Completeness state.
            **links: hypothesis_id, goal_id, session_id, run_id.

        Returns:
            Namespace with ``revision`` (``artifact_id``, ``revision_id``) and ``created``.
        """
        latest = self._latest(artifact_id) if artifact_id else None
        if latest is None:
            subject, universe = subject or "", (universe or "").strip()
            evidence = list(evidence or [])
            verification_status = verification_status or "unverified"
            completeness = completeness or "complete"
        else:
            subject, universe = latest["subject"], latest["universe"]
            old_evidence = json.loads(latest["evidence_json"])
            evidence = old_evidence if evidence is None else list(evidence)
            unchanged = (content == latest["content"] and data_as_of == latest["data_as_of"]
                         and evidence == old_evidence
                         and all(links.get(k) in (None, latest[k]) for k in _LINKS))
            verification_status = verification_status or (latest["verification_status"] if unchanged else "unverified")
            completeness = completeness or latest["completeness"]
            links = {k: links.get(k) or latest[k] for k in _LINKS}
        links = {k: links.get(k) for k in _LINKS}
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        provenance_hash = hashlib.sha256(_canonical({
            "subject": subject, "universe": universe, "data_as_of": data_as_of, "evidence": evidence,
            "verification_status": verification_status, "completeness": completeness, **links,
        }).encode("utf-8")).hexdigest()
        if latest is None:
            artifact_id, number, previous = f"ra_{uuid.uuid4().hex[:12]}", 1, None
        else:
            number, previous = latest["revision_number"] + 1, latest["revision_id"]
        revision_id = f"{artifact_id}_r{number}"
        identity_hash = hashlib.sha256(f"{artifact_id}:{content_hash}:{provenance_hash}".encode("ascii")).hexdigest()
        with self.conn:
            self.conn.execute(
                "INSERT INTO research_artifact_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (revision_id, artifact_id, number, previous, subject, universe, content, content_hash,
                 provenance_hash, identity_hash, data_as_of, _now(), _canonical(evidence), verification_status,
                 completeness, *links.values()))
        return SimpleNamespace(revision=SimpleNamespace(artifact_id=artifact_id, revision_id=revision_id,
                                                        revision_number=number), created=True)

    def close(self) -> None:
        """Close the connection."""
        self.conn.close()


class LegacyHypotheses:
    """The old ``hypotheses.json`` registry."""

    def __init__(self, path: Path) -> None:
        """Bind to the JSON file (created on first write).

        Args:
            path: Registry file.
        """
        self.path = path

    def _records(self) -> list[dict[str, Any]]:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []

    def _write(self, records: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")

    def create(self, *, title: str, thesis: str, universe: str = "", signal_definition: str = "",
               data_sources: list[str] | None = None, skills: list[str] | None = None,
               invalidation_notes: str = "", status: str = "exploring") -> SimpleNamespace:
        """Append a hypothesis record.

        Args:
            title: Title.
            thesis: Thesis.
            universe: Universe.
            signal_definition: Signal.
            data_sources: Data sources.
            skills: Skills.
            invalidation_notes: Invalidation notes.
            status: Status.

        Returns:
            Namespace with ``hypothesis_id``.
        """
        now = _now()
        hypothesis_id = "hyp_" + hashlib.sha256(f"{title}|{now}|{uuid.uuid4().hex}".encode()).hexdigest()[:12]
        records = self._records()
        records.append({
            "hypothesis_id": hypothesis_id, "title": title, "thesis": thesis, "status": status,
            "universe": universe, "signal_definition": signal_definition, "data_sources": data_sources or [],
            "skills": skills or [], "run_cards": [], "invalidation_notes": invalidation_notes,
            "created_at": now, "updated_at": now,
        })
        self._write(records)
        return SimpleNamespace(hypothesis_id=hypothesis_id)

    def update(self, hypothesis_id: str, **changes: Any) -> None:
        """Change fields of one record.

        Args:
            hypothesis_id: Record id.
            **changes: Fields to set.
        """
        records = self._records()
        for record in records:
            if record["hypothesis_id"] == hypothesis_id:
                record.update(changes, updated_at=_now())
        self._write(records)

    def link_backtest(self, hypothesis_id: str, *, run_card_path: str = "", backtest_run_dir: str = "",
                      metrics: dict[str, Any] | None = None, validation: dict[str, Any] | None = None,
                      notes: str = "") -> None:
        """Append a run-card link as the old registry did.

        Args:
            hypothesis_id: Record id.
            run_card_path: Run card path.
            backtest_run_dir: Run directory.
            metrics: Metrics summary.
            validation: Robustness results.
            notes: Note.
        """
        link: dict[str, Any] = {"run_card_path": run_card_path, "backtest_run_dir": backtest_run_dir,
                                "metrics": metrics or {}, "notes": notes, "linked_at": _now()}
        if validation is not None:
            link["validation"] = validation
        records = self._records()
        for record in records:
            if record["hypothesis_id"] == hypothesis_id:
                record["run_cards"].append(link)
        self._write(records)
