"""One-time import of the old research stores into projects.

Reads every location the old stores could use and leaves them untouched:

* hypotheses JSON → hypothesis ideas, run cards → run edges;
* SDM SQLite → strategy and factor ideas with governance, bench history,
  decay snapshots and adaptation bindings;
* research-artifact revisions (three possible databases) → notes that keep
  revision numbers and all three hashes, with the verbatim hash inputs in
  ``legacy_provenance``;
* strategy-discovery regime evidence → ``projects/_evidence/``, re-keyed from
  ``sdm:<id>`` to the idea id.

Everything lands in one project named "Imported". An id map
(``_import/id_map.json``) makes a re-run import only what is new, and keeps
old ``artifact_id`` / ``sdm:<id>`` / ``hyp_<id>`` references resolving.

Copied databases can hold two valid histories under one artifact id: a
revision found in several databases with the same identity hash is imported
once; the same revision number with different identity hashes is a conflict,
reported with every source database named, and that series is imported only
up to its last shared revision.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root

from . import ids
from .files import locked, settings, write_atomic
from .models import Idea, NoteRevision
from .evidence_store import EvidenceStore
from .legacy import artifact_from_row, bench_from_row, decay_from_row, read_hypotheses
from .runrefs import to_ref
from .store import FINANCIAL_FACTS_SCHEMA, ProjectStore

_IMPORT_QUESTION = "Research imported from the hypotheses, SDM, research-artifact and strategy-discovery stores."

_PATH_KEYS = ("artifact_path", "path", "file_path", "run_dir", "source_path")


@dataclass
class LegacySources:
    """Where the old stores live; each list may hold paths that do not exist.

    Attributes:
        hypotheses: Hypotheses JSON files.
        strategy_store: SDM SQLite databases.
        research_artifacts: Databases that may hold research-artifact revisions.
        evidence: Strategy-discovery evidence databases.
    """

    hypotheses: list[Path] = field(default_factory=list)
    strategy_store: list[Path] = field(default_factory=list)
    research_artifacts: list[Path] = field(default_factory=list)
    evidence: list[Path] = field(default_factory=list)


@dataclass
class ImportReport:
    """What one import run did."""

    sources_read: list[str] = field(default_factory=list)
    hypotheses: int = 0
    strategies: int = 0
    run_edges: int = 0
    benches: int = 0
    decay_snapshots: int = 0
    notes: int = 0
    revisions: int = 0
    evidence_rows: int = 0
    moved_to_benching: list[str] = field(default_factory=list)
    unrooted_paths: list[str] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form.

        Returns:
            The report as a dict.
        """
        return dict(self.__dict__)


def discover_sources() -> LegacySources:
    """List every location the old stores read, from config and defaults.

    Returns:
        Candidate paths, de-duplicated, existing or not.
    """
    paths = get_env_config().paths
    home_vt = Path.home() / ".vibe-trading"
    runtime = get_runtime_root()

    def pick(*candidates: str | Path) -> list[Path]:
        out: list[Path] = []
        for item in candidates:
            if isinstance(item, str):
                if not item.strip():
                    continue
                item = Path(item.strip()).expanduser()
            resolved = item.expanduser().absolute()
            if resolved not in out:
                out.append(resolved)
        return out

    return LegacySources(
        hypotheses=pick(paths.vibe_trading_hypotheses_path, home_vt / "hypotheses.json"),
        strategy_store=pick(paths.vibe_trading_strategy_store_db_path, home_vt / "strategy_store.db"),
        research_artifacts=pick(
            runtime / "sessions.db",
            paths.vibe_trading_goal_db_path,
            paths.vibe_trading_research_artifact_db_path,
        ),
        evidence=pick(
            paths.vibe_trading_strategy_discovery_db_path,
            runtime / "strategy_discovery.db",
            home_vt / "strategy_discovery.db",
        ),
    )


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


class _Row(dict):
    """A row whose missing columns (older schemas) read as None."""

    def __missing__(self, key: str) -> None:
        return None


class Importer:
    """Import the old stores into a :class:`ProjectStore`."""

    def __init__(self, store: ProjectStore, sources: LegacySources | None = None) -> None:
        """Bind the importer.

        Args:
            store: Destination store.
            sources: Legacy locations; discovered from config when None.
        """
        self.store = store
        self.sources = sources or discover_sources()
        self.state_dir = store.root / "_import"
        self.map_path = self.state_dir / "id_map.json"
        self.id_map: dict[str, str] = {}
        self.report = ImportReport()
        self._pid: str | None = None

    # -- helpers ----------------------------------------------------------------

    def _ref(self, path: str | None) -> dict[str, Any] | None:
        if not path:
            return None
        ref = to_ref(path)
        if ref.unrooted:
            self.report.unrooted_paths.append(str(path))
        return ref.to_dict()

    @property
    def project_id(self) -> str:
        """The import project, created when the first record is written.

        Created lazily so an install with nothing to import (a fresh
        ``sessions.db`` always exists) gets no empty project.

        Returns:
            The "Imported" project's id.
        """
        if self._pid is None:
            self._pid = self._existing_project() or self._create_project()
        return self._pid

    def _existing_project(self) -> str | None:
        pid = self.id_map.get("__imported_project__")
        if pid and self.store.get_project(pid) is not None:
            return pid
        name = settings().get("imported_project_name", "Imported")
        for project in self.store.list_projects():
            if project.name == name and project.question == _IMPORT_QUESTION:
                self.id_map["__imported_project__"] = project.project_id
                return project.project_id
        return None

    def _create_project(self) -> str:
        name = settings().get("imported_project_name", "Imported")
        project = self.store.create_project(name, _IMPORT_QUESTION, source="agent")
        self.id_map["__imported_project__"] = project.project_id
        return project.project_id

    def _recover_map(self) -> None:
        """Rebuild the id map from what the store holds.

        The store is the record of what was imported; the map file is only a
        cache of it. A run killed after writing an idea or a revision but
        before saving the map would otherwise import that record twice.
        """
        for idea in self.store.list_ideas():
            for legacy in idea.legacy_ids:
                self.id_map[legacy] = idea.idea_id
        existing = self._existing_project()
        for note in self.store.list_notes(existing) if existing else ():
            first = self.store.revisions(note.note_id)[0]
            if first.legacy_provenance:
                self.id_map[first.legacy_provenance["artifact_id"]] = note.note_id

    def _save_map(self) -> None:
        write_atomic(self.map_path, json.dumps(self.id_map, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    def resolve_legacy_id(self, legacy_id: str) -> str | None:
        """Map an old id to its new one.

        Args:
            legacy_id: A ``hyp_``, SDM, ``sdm:`` or ``ra_`` id.

        Returns:
            The idea or note id, or None when it was not imported.
        """
        return self.id_map.get(legacy_id)

    # -- entry point --------------------------------------------------------------

    def run(self) -> ImportReport:
        """Import everything new, under the root lock.

        Returns:
            The report, also written to ``_import/report.json``.
        """
        with locked(self.store.root / ".lock"):
            if self.map_path.exists():
                self.id_map = json.loads(self.map_path.read_text(encoding="utf-8"))
            self._recover_map()
            for step in (self._hypotheses, self._strategy_store, self._research_artifacts, self._evidence):
                try:
                    step()
                except Exception as exc:  # noqa: BLE001 - one bad source must not stop the rest
                    self.report.errors.append(f"{step.__name__.lstrip('_')}: {type(exc).__name__}: {exc}")
                self._save_map()
            self.report.unrooted_paths = sorted(set(self.report.unrooted_paths))
            write_atomic(self.state_dir / "report.json",
                         json.dumps(self.report.to_dict(), ensure_ascii=False, indent=2) + "\n")
        return self.report

    # -- hypotheses ---------------------------------------------------------------

    def _hypotheses(self) -> None:
        for path in self.sources.hypotheses:
            if not path.is_file():
                continue
            self.report.sources_read.append(str(path))
            for hyp in read_hypotheses(path):
                legacy = hyp.hypothesis_id
                if not legacy:
                    continue
                try:
                    self._hypothesis(hyp)
                except Exception as exc:  # noqa: BLE001 - one bad record must not stop the rest
                    self.report.errors.append(f"hypothesis {legacy} in {path}: {type(exc).__name__}: {exc}")

    def _hypothesis(self, hyp: Any) -> None:
        """Import one hypothesis, or add the run cards linked to it since."""
        legacy = hyp.hypothesis_id
        idea = self.store.get_idea(self.id_map[legacy]) if legacy in self.id_map else None
        if idea is None:
            idea = self.store.create_idea(
                self.project_id,
                kind="hypothesis",
                title=hyp.title or legacy,
                thesis=hyp.thesis,
                stage=hyp.status,
                universe=hyp.universe,
                signal_definition=hyp.signal_definition,
                data_sources=hyp.data_sources,
                skills=hyp.skills,
                invalidation_notes=hyp.invalidation_notes,
                legacy_ids=[legacy],
                stamp=hyp.created_at or None,
            )
            self.id_map[legacy] = idea.idea_id
            self.report.hypotheses += 1
        for card in hyp.run_cards:
            self._run_card_edge(idea, card)

    def _run_card_edge(self, idea: Idea, card: dict[str, Any]) -> None:
        run_dir = card.get("backtest_run_dir") or (
            str(Path(card["run_card_path"]).parent) if card.get("run_card_path") else ""
        )
        dst = self._ref(run_dir) if run_dir else {"root": "none", "path": card.get("linked_at") or ""}
        attrs = {
            "metrics": card.get("metrics") or {},
            "validation": card.get("validation"),
            "notes": card.get("notes") or "",
            "run_card_ref": self._ref(card.get("run_card_path")),
            "linked_at": card.get("linked_at"),
        }
        _, added = self.store.add_edge(self.project_id, kind="run", src=idea.idea_id, dst=dst,
                                       attrs={k: v for k, v in attrs.items() if v is not None})
        self.report.run_edges += int(added)

    # -- SDM ----------------------------------------------------------------------

    def _strategy_store(self) -> None:

        for path in self.sources.strategy_store:
            if not path.is_file():
                continue
            conn = _open_ro(path)
            try:
                if not _has_table(conn, "artifacts"):
                    continue
                self.report.sources_read.append(str(path))
                rows = [_Row(dict(r)) for r in conn.execute("SELECT * FROM artifacts ORDER BY created_at, rowid")]
                bindings = {}
                if _has_table(conn, "adaptation_bindings"):
                    bindings = {r["artifact_id"]: json.loads(r["contract"]) for r in conn.execute("SELECT * FROM adaptation_bindings")}
                created: list[tuple[str, Any]] = []
                for row in rows:
                    try:
                        imported = self._sdm_record(conn, row)
                    except Exception as exc:  # noqa: BLE001 - one bad record must not stop the rest
                        self.report.errors.append(f"SDM record {row['id']} in {path}: {type(exc).__name__}: {exc}")
                        continue
                    created.append(imported)
                for idea_id, artifact in created:
                    if artifact.derived_from:
                        parent = self.id_map.get(artifact.derived_from)
                        contract = bindings.get(artifact.id)
                        if contract is not None and contract.get("run_dir"):
                            contract = dict(contract)
                            contract["run_ref"] = self._ref(contract.pop("run_dir"))
                        self.store.add_edge(self.project_id, kind="derived_from", src=idea_id,
                                            dst=parent or artifact.derived_from,
                                            attrs={"contract": contract} if contract is not None else {})
                    if artifact.hypothesis_id and self.id_map.get(artifact.hypothesis_id):
                        self.store.add_edge(self.project_id, kind="idea", src=idea_id,
                                            dst=self.id_map[artifact.hypothesis_id],
                                            attrs={"relation": "hypothesis"})
            finally:
                conn.close()

    def _sdm_record(self, conn: sqlite3.Connection, row: Any) -> tuple[str, Any]:
        """Import one SDM record with its history, or add history recorded since.

        Benches and snapshots are written with ``once``, so a re-run (also one
        after a crash halfway through a record) adds only what is missing.
        """
        legacy = row["id"]
        artifact = artifact_from_row(row)
        benches = [
            bench_from_row(_Row(dict(b)))
            for b in conn.execute("SELECT * FROM bench_history WHERE artifact_id = ? ORDER BY id", (legacy,))
        ] if _has_table(conn, "bench_history") else []
        idea = self.store.get_idea(self.id_map[legacy]) if legacy in self.id_map else None
        if idea is None:
            lifecycle = artifact.status.value
            if lifecycle in ("active", "monitoring") and not benches:
                lifecycle = "benching"
            idea = self._create_sdm_idea(artifact, lifecycle, legacy)
            if lifecycle != artifact.status.value:
                self.report.moved_to_benching.append(legacy)
            self.report.strategies += 1
        self.id_map[legacy] = idea.idea_id
        self.id_map[f"sdm:{legacy}"] = idea.idea_id
        for bench in benches:
            if bench.run_dir:
                self._ref(bench.run_dir)
            if self.store.record_bench(replace(bench, artifact_id=idea.idea_id), once=True) is not None:
                self.report.benches += 1
        if _has_table(conn, "decay_snapshots"):
            for snap_row in conn.execute("SELECT * FROM decay_snapshots WHERE artifact_id = ? ORDER BY id", (legacy,)):
                snap = decay_from_row(_Row(dict(snap_row)))
                if self.store.record_decay(replace(snap, artifact_id=idea.idea_id), once=True) is not None:
                    self.report.decay_snapshots += 1
        return idea.idea_id, artifact

    def _create_sdm_idea(self, artifact: Any, lifecycle: str, legacy: str) -> Idea:
        """Create the idea for one SDM artifact, keeping its recorded state."""
        return self.store.create_idea(
            self.project_id,
            kind=artifact.type.value,
            title=artifact.name,
            universe=artifact.universe,
            lifecycle=lifecycle,
            signal_definition=artifact.signal_definition or "",
            source_paper=artifact.source_paper,
            source_url=artifact.source_url,
            formula_latex=artifact.formula_latex,
            theme=artifact.theme,
            columns_required=artifact.columns_required,
            decay_horizon=artifact.decay_horizon,
            entry_rules=artifact.entry_rules,
            exit_rules=artifact.exit_rules,
            position_sizing=artifact.position_sizing,
            signal_engine_ref=self._ref(artifact.signal_engine_path),
            run_ref=self._ref(artifact.run_dir),
            disabled_at=artifact.disabled_at,
            disabled_reason=artifact.disabled_reason,
            developer=artifact.developer,
            owner=artifact.owner,
            validator=artifact.validator,
            approver=artifact.approver,
            model_version=artifact.model_version,
            artifact_version=artifact.artifact_version,
            model_tier=artifact.model_tier.value if artifact.model_tier else None,
            intended_use=artifact.intended_use,
            limitations=artifact.limitations,
            validation_status=artifact.validation_status.value,
            validation_date=artifact.validation_date,
            legacy_ids=[legacy, f"sdm:{legacy}"],
            stamp=artifact.created_at or None,
            imported=True,
        )

    # -- research artifacts ---------------------------------------------------------

    def _research_artifacts(self) -> None:
        by_artifact: dict[str, dict[int, dict[str, tuple[dict[str, Any], list[str]]]]] = defaultdict(lambda: defaultdict(dict))
        seen_files: set[Path] = set()
        for path in self.sources.research_artifacts:
            if not path.is_file() or path.resolve() in seen_files:
                continue
            seen_files.add(path.resolve())
            conn = _open_ro(path)
            try:
                if not _has_table(conn, "research_artifact_revisions"):
                    continue
                self.report.sources_read.append(str(path))
                for row in conn.execute("SELECT * FROM research_artifact_revisions"):
                    record = dict(row)
                    variants = by_artifact[record["artifact_id"]][int(record["revision_number"])]
                    if record["identity_hash"] in variants:
                        variants[record["identity_hash"]][1].append(str(path))
                    else:
                        variants[record["identity_hash"]] = (record, [str(path)])
            finally:
                conn.close()
        for artifact_id in sorted(by_artifact):
            self._import_series(artifact_id, by_artifact[artifact_id])

    def _import_series(self, artifact_id: str,
                       numbers: dict[int, dict[str, tuple[dict[str, Any], list[str]]]]) -> None:
        note_id = self.id_map.get(artifact_id)
        have = {r.revision_number: r for r in self.store.revisions(note_id)} if note_id else {}
        for number in range(1, max(numbers) + 1):
            variants = numbers.get(number, {})
            if len(variants) != 1:
                self.report.conflicts.append({
                    "artifact_id": artifact_id,
                    "revision_number": number,
                    "reason": "missing revision" if not variants else "different revisions under one number",
                    "variants": [
                        {"identity_hash": identity, "sources": sorted(set(sources))}
                        for identity, (_, sources) in sorted(variants.items())
                    ],
                    "imported_through": number - 1,
                })
                return
            identity, (record, sources) = next(iter(variants.items()))
            existing = have.get(number)
            if existing is not None:
                stored = (existing.legacy_provenance or {}).get("identity_hash")
                if stored != identity:
                    self.report.conflicts.append({
                        "artifact_id": artifact_id,
                        "revision_number": number,
                        "reason": "differs from the revision imported earlier",
                        "variants": [{"identity_hash": identity, "sources": sorted(set(sources))},
                                     {"identity_hash": stored, "sources": ["already imported"]}],
                        "imported_through": number - 1,
                    })
                    return
                continue
            if note_id is None:
                note_id = ids.new_id("note")
                self.id_map[artifact_id] = note_id
                self.report.notes += 1
            self._write_imported_revision(note_id, record, sorted(set(sources)))
            self.report.revisions += 1

    def _write_imported_revision(self, note_id: str, record: dict[str, Any], sources: list[str]) -> None:
        from .financial_facts import decode_financial_facts

        evidence = json.loads(record["evidence_json"])
        inputs = {
            "subject": record["subject"],
            "universe": record["universe"],
            "data_as_of": record["data_as_of"],
            "evidence": evidence,
            "verification_status": record["verification_status"],
            "completeness": record["completeness"],
            "hypothesis_id": record["hypothesis_id"],
            "goal_id": record["goal_id"],
            "session_id": record["session_id"],
            "run_id": record["run_id"],
        }
        schema = None
        try:
            decode_financial_facts(record["content"])
            schema = FINANCIAL_FACTS_SCHEMA
        except Exception:  # noqa: BLE001 - not a financial-facts document
            schema = None
        number = int(record["revision_number"])
        idea_id = self.id_map.get(record["hypothesis_id"] or "")
        revision = NoteRevision(
            revision_id=f"{note_id}_r{number}",
            note_id=note_id,
            project_id=self.project_id,
            revision_number=number,
            previous_revision_id=f"{note_id}_r{number - 1}" if number > 1 else None,
            subject=record["subject"],
            universe=record["universe"],
            content=record["content"],
            content_hash=record["content_hash"],
            provenance_hash=record["provenance_hash"],
            identity_hash=record["identity_hash"],
            data_as_of=record["data_as_of"],
            created_at=record["created_at"],
            evidence=tuple(evidence),
            verification_status=record["verification_status"],
            completeness=record["completeness"],
            schema=schema,
            idea_id=idea_id,
            goal_id=record["goal_id"],
            session_id=record["session_id"],
            run_id=record["run_id"],
            source="agent",
            legacy_provenance={
                "artifact_id": record["artifact_id"],
                "revision_id": record["revision_id"],
                "previous_revision_id": record["previous_revision_id"],
                "content_hash": record["content_hash"],
                "provenance_hash": record["provenance_hash"],
                "identity_hash": record["identity_hash"],
                "inputs": inputs,
                "sources": sources,
            },
        )
        with locked(self.store.project_dir(self.project_id) / ".lock"):
            self.store._write_revision(revision)
        if idea_id:
            self.store.add_edge(self.project_id, kind="idea", src=note_id, dst=idea_id)
        for position, item in enumerate(evidence):
            if not isinstance(item, dict):
                continue
            for key in _PATH_KEYS:
                value = item.get(key)
                if isinstance(value, str) and Path(value).is_absolute():
                    self.store.add_edge(self.project_id, kind="evidence_path", src=note_id, dst=self._ref(value),
                                        attrs={"revision": number, "evidence_index": position, "field": key})

    # -- evidence -----------------------------------------------------------------

    def _evidence(self) -> None:

        rows = []
        for path in self.sources.evidence:
            if not path.is_file():
                continue
            conn = _open_ro(path)
            try:
                if not _has_table(conn, EvidenceStore.TABLE):
                    continue
                self.report.sources_read.append(str(path))
                for record in conn.execute(f"SELECT * FROM {EvidenceStore.TABLE}"):
                    row = EvidenceStore._row_from_record(record)
                    if row is None:
                        continue
                    if row.strategy_id.startswith("sdm:"):
                        mapped = self.id_map.get(row.strategy_id)
                        if mapped is None:
                            self.report.errors.append(f"evidence row for unknown SDM record {row.strategy_id}")
                            continue
                        row = replace(row, strategy_id=mapped)
                    rows.append(row)
            finally:
                conn.close()
        if not rows:
            return
        target = EvidenceStore(evidence_db_path(self.store))
        # A row already in the new store was imported before or refreshed since;
        # either way the old store's copy must not overwrite it.
        present = {(row.strategy_id, row.regime) for row in target.get_rows()}
        fresh = [row for row in rows if (row.strategy_id, row.regime) not in present]
        if fresh:
            self.report.evidence_rows += target.upsert_rows(fresh)


def legacy_id_map(store: ProjectStore) -> dict[str, str]:
    """Return the import's map from old ids to idea and note ids.

    Args:
        store: Project store.

    Returns:
        ``{old id: new id}``; empty when nothing was imported.
    """
    path = store.root / "_import" / "id_map.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {k: v for k, v in loaded.items() if isinstance(v, str) and not k.startswith("__")}


def evidence_db_path(store: ProjectStore) -> Path:
    """Return the regime-evidence cache of a store.

    Args:
        store: Project store.

    Returns:
        ``<root>/_evidence/evidence.db``, which is ``default_db_path()`` for the
        default store.
    """
    return store.root / "_evidence" / "evidence.db"
