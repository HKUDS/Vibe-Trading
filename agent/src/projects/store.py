"""The project store: one folder per research topic, files as the source of truth.

Layout under ``<runtime root>/projects/``::

    prj_<id>/project.md                     display name, question, status
    prj_<id>/ideas/idea_<id>.md             hypothesis | strategy | factor
    prj_<id>/ideas/idea_<id>.benches.jsonl  bench results, deduplicated
    prj_<id>/ideas/idea_<id>.decay.jsonl    decay snapshots
    prj_<id>/notes/note_<id>/r0001.md       immutable note revisions
    prj_<id>/links.jsonl                    every edge
    index.db                                rebuildable index

Every write takes the project's cross-process lock; creating a project or an
idea also takes the root lock, under which the global idea-id and SDM
``(name, universe)`` uniqueness are checked. What the user wrote
(``source: user``) cannot be changed by anyone else, and text that looks like
a credential, card number or identity number is refused.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from src.config.paths import get_runtime_root
from src.memory.store import find_sensitive
from src.projects.sdm_models import (
    BENCH_TYPES,
    ArtifactStatus,
    BenchCategory,
    BenchResult,
    DecaySignal,
    DecaySnapshot,
    ModelTier,
    ValidationStatus,
    validate_validation_status_transition,
)

from . import ids
from .files import append_jsonl, limit, locked, read_entry, read_jsonl, render_entry, write_atomic
from .index import ProjectIndex
from .models import (
    EDGE_KINDS,
    KINDS,
    LIFECYCLES,
    PROJECT_STATUSES,
    SOURCES,
    STAGES,
    TEXT_FIELDS,
    Edge,
    Idea,
    NoteRevision,
    Project,
)
from .runrefs import RunRef, to_ref

if TYPE_CHECKING:
    from .notes_export import NoteExport

FINANCIAL_FACTS_SCHEMA = "financial-facts/v1"
_REVISION_RE = re.compile(r"^(note_[0-9a-f]{12})_r(\d+)$")
_REVISION_FILE_RE = re.compile(r"^r(\d{4,})\.md$")
_BENCH_METRICS = (
    "ic_mean", "ic_std", "ir", "ic_positive_ratio", "t_stat",
    "sharpe", "annual_return", "max_drawdown", "calmar",
)
_BENCH_WINDOW = ("train_start", "train_end", "test_start", "test_end")

logger = logging.getLogger(__name__)
_limit = limit


class ProjectRefused(ValueError):
    """A write the store will not make: a secret, an owner rule or a limit."""


def now_iso() -> str:
    """Return the current UTC time with microseconds (patched in tests).

    Returns:
        ISO-8601 timestamp.
    """
    return datetime.now(timezone.utc).isoformat()


def default_root() -> Path:
    """Return ``<runtime root>/projects``.

    Returns:
        The store root.
    """
    return get_runtime_root() / "projects"


def _no_nan(value: Any) -> Any:
    """Return None for a NaN float, as SQLite stored one; anything else as is."""
    return None if isinstance(value, float) and math.isnan(value) else value


def _provenance_of(revision: NoteRevision) -> dict[str, Any]:
    """Return a revision's provenance in the form ``save_note`` hashes."""
    return {
        "subject": revision.subject,
        "universe": revision.universe,
        "data_as_of": revision.data_as_of,
        "evidence": list(revision.evidence),
        "verification_status": revision.verification_status,
        "completeness": revision.completeness,
        "schema": revision.schema,
        "idea_id": revision.idea_id,
        "goal_id": revision.goal_id,
        "session_id": revision.session_id,
        "run_id": revision.run_id,
    }


def canonical_json(value: object) -> str:
    """Serialize for hashing exactly as the research-artifact store did.

    Args:
        value: JSON-compatible value.

    Returns:
        Compact, key-sorted JSON.
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def note_hashes(note_id: str, content: str, provenance: dict[str, Any]) -> tuple[str, str, str]:
    """Return ``(content_hash, provenance_hash, identity_hash)`` of a revision.

    The formulas are the research-artifact store's, so an imported revision's
    stored hashes recompute from its verbatim ``legacy_provenance`` inputs.

    Args:
        note_id: Series id the identity hash binds to.
        content: Revision content, verbatim.
        provenance: The provenance inputs.

    Returns:
        The three hex digests.
    """
    content_hash = _sha256(content)
    provenance_hash = _sha256(canonical_json(provenance))
    identity_hash = hashlib.sha256(f"{note_id}:{content_hash}:{provenance_hash}".encode("ascii")).hexdigest()
    return content_hash, provenance_hash, identity_hash


def _check_source(source: str) -> str:
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)}")
    return source


def _refuse_secret(label: str, text: str) -> None:
    kind = find_sensitive(text)
    if kind:
        raise ProjectRefused(f"{label} looks like it contains a {kind}; it was not saved")


def _clip_check(label: str, text: str, cap_name: str) -> str:
    if not isinstance(text, str):
        raise ValueError(f"{label} must be a string")
    cap = limit(cap_name)
    if len(text) > cap:
        raise ProjectRefused(f"{label} is {len(text)} characters; the limit is {cap}")
    return text


def _owner_check(existing_source: str, source: str, what: str) -> None:
    if existing_source == "user" and source != "user":
        raise ProjectRefused(f"{what} was written by the user and can only be changed by the user")


class ProjectStore:
    """Read and write projects under one root."""

    def __init__(self, root: Path | str | None = None) -> None:
        """Open the store, creating the root and index if needed.

        A missing index is rebuilt from the files, so deleting ``index.db``
        loses nothing. So is one that a failed index write marked stale: the
        files are written first and are the record, the index only answers
        searches.

        Args:
            root: Store root; ``<runtime root>/projects`` when None.
        """
        self.root = Path(root) if root is not None else default_root()
        self.root.mkdir(parents=True, exist_ok=True)
        fresh_index = not (self.root / "index.db").exists()
        self.index = ProjectIndex(self.root / "index.db")
        if self._stale_marker.exists() or (
            fresh_index and any(ids.kind_of(p.name) == "prj" for p in self.root.iterdir())
        ):
            self.rebuild_index()

    def close(self) -> None:
        """Close the index connection."""
        self.index.close()

    # -- paths ----------------------------------------------------------------

    def project_dir(self, project_id: str) -> Path:
        """Return the folder of a project.

        Args:
            project_id: Project id; validated before it touches a path.

        Returns:
            The folder path.
        """
        return self.root / ids.check_id(project_id, "prj")

    @property
    def _stale_marker(self) -> Path:
        return self.root / "index.stale"

    def _indexed(self, write: Any, *args: Any) -> None:
        """Apply one index write; on failure mark the index for a rebuild.

        The file write before it already succeeded, so the call must not fail
        and the caller must not retry: a retry would hit the dedup path and
        never reach the index again.
        """
        try:
            write(*args)
        except sqlite3.Error as exc:
            logger.warning("project index write failed, rebuilding on next open: %s", exc)
            self._stale_marker.touch()

    def _project_lock(self, project_id: str) -> Any:
        folder = self.project_dir(project_id)
        if not folder.is_dir():
            raise KeyError(f"project not found: {project_id}")
        return locked(folder / ".lock")

    def _root_lock(self) -> Any:
        return locked(self.root / ".lock")

    def _idea_path(self, project_id: str, idea_id: str) -> Path:
        return self.project_dir(project_id) / "ideas" / f"{idea_id}.md"

    def _note_dir(self, project_id: str, note_id: str) -> Path:
        return self.project_dir(project_id) / "notes" / note_id

    def _links_path(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "links.jsonl"

    # -- projects ---------------------------------------------------------------

    def create_project(
        self,
        name: str,
        question: str = "",
        *,
        source: str = "agent",
        session_id: str | None = None,
        turn_id: str | None = None,
    ) -> Project:
        """Create a project.

        Args:
            name: Display name.
            question: The research question.
            source: Author: agent, user or mcp.
            session_id: Session that created it.
            turn_id: Turn that created it.

        Returns:
            The new project.

        Raises:
            ProjectRefused: For a secret or an over-long field.
            ValueError: For an empty name or an unknown source.
        """
        _check_source(source)
        name = _clip_check("name", (name or "").strip(), "name_chars")
        question = _clip_check("question", (question or "").strip(), "question_chars")
        if not name:
            raise ValueError("a project needs a name")
        _refuse_secret("the project", f"{name}\n{question}")
        with self._root_lock():
            while True:
                project_id = ids.new_id("prj")
                if not (self.root / project_id).exists():
                    break
            stamp = now_iso()
            project = Project(project_id, name, question, "active", source, session_id, turn_id, stamp, stamp)
            self.project_dir(project_id).mkdir()
            with self._project_lock(project_id):
                self._write_project(project)
        return project

    def _write_project(self, project: Project) -> None:
        meta = project.to_dict()
        question = meta.pop("question")
        write_atomic(self.project_dir(project.project_id) / "project.md", render_entry(meta, question))
        self._indexed(self.index.put_project, project)

    def get_project(self, project_id: str) -> Project | None:
        """Return a project, or None when it does not exist.

        Args:
            project_id: Project id.

        Returns:
            The project or None.
        """
        path = self.project_dir(project_id) / "project.md"
        if not path.exists():
            return None
        meta, body = read_entry(path)
        return Project(**{**meta, "question": body})

    def list_projects(self) -> list[Project]:
        """Return every project, newest update first.

        Returns:
            Projects.
        """
        projects = [
            self.get_project(path.name)
            for path in self.root.iterdir()
            if path.is_dir() and ids.kind_of(path.name) == "prj"
        ]
        return sorted((p for p in projects if p), key=lambda p: p.updated_at, reverse=True)

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        question: str | None = None,
        status: str | None = None,
        source: str = "agent",
    ) -> Project:
        """Change a project's name, question or status.

        Args:
            project_id: Project id.
            name: New display name.
            question: New research question.
            status: ``active`` or ``archived``.
            source: Author of the change.

        Returns:
            The updated project.

        Raises:
            KeyError: If the project does not exist.
            ProjectRefused: For a user-owned project changed by another source,
                a secret or an over-long field.
        """
        _check_source(source)
        with self._project_lock(project_id):
            project = self.get_project(project_id)
            if project is None:
                raise KeyError(f"project not found: {project_id}")
            _owner_check(project.source, source, "this project")
            changes: dict[str, Any] = {}
            if name is not None:
                changes["name"] = _clip_check("name", name.strip(), "name_chars")
                if not changes["name"]:
                    raise ValueError("a project needs a name")
            if question is not None:
                changes["question"] = _clip_check("question", question.strip(), "question_chars")
            if status is not None:
                if status not in PROJECT_STATUSES:
                    raise ValueError(f"status must be one of {', '.join(PROJECT_STATUSES)}")
                changes["status"] = status
            _refuse_secret("the project", f"{changes.get('name', '')}\n{changes.get('question', '')}")
            project = replace(project, **changes, updated_at=now_iso())
            self._write_project(project)
            return project

    # -- ideas ------------------------------------------------------------------

    def find_idea_path(self, idea_id: str) -> Path | None:
        """Locate an idea file by its global id without the index.

        Args:
            idea_id: Idea id.

        Returns:
            The file, or None.
        """
        idea_id = ids.check_id(idea_id, "idea")
        matches = list(self.root.glob(f"prj_*/ideas/{idea_id}.md"))
        return matches[0] if matches else None

    def get_idea(self, idea_id: str) -> Idea | None:
        """Return an idea by id, or None.

        Args:
            idea_id: Idea id.

        Returns:
            The idea or None.
        """
        path = self.find_idea_path(idea_id)
        if path is None:
            return None
        meta, body = read_entry(path)
        return Idea.from_dict({**meta, "thesis": body})

    def list_ideas(
        self,
        *,
        project_id: str | None = None,
        kind: str | None = None,
        stage: str | None = None,
        lifecycle: str | None = None,
        universe: str | None = None,
    ) -> list[Idea]:
        """List ideas from the files, newest creation first.

        Args:
            project_id: Limit to one project.
            kind: Kind filter.
            stage: Stage filter.
            lifecycle: Lifecycle filter.
            universe: Exact universe filter.

        Returns:
            Matching ideas.
        """
        pattern = f"{ids.check_id(project_id, 'prj')}/ideas/idea_*.md" if project_id else "prj_*/ideas/idea_*.md"
        ideas: list[Idea] = []
        for path in self.root.glob(pattern):
            if ids.kind_of(path.stem) != "idea":
                continue
            meta, body = read_entry(path)
            idea = Idea.from_dict({**meta, "thesis": body})
            if kind and idea.kind != kind:
                continue
            if stage and idea.stage != stage:
                continue
            if lifecycle and idea.lifecycle != lifecycle:
                continue
            if universe is not None and idea.universe != universe:
                continue
            ideas.append(idea)
        return sorted(ideas, key=lambda i: (i.created_at, i.idea_id), reverse=True)

    def _write_idea(self, idea: Idea) -> None:
        meta = idea.to_dict()
        thesis = meta.pop("thesis")
        write_atomic(self._idea_path(idea.project_id, idea.idea_id), render_entry(meta, thesis))
        self._indexed(self.index.put_idea, idea)

    def _validate_idea(self, idea: Idea) -> None:
        if idea.kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if idea.stage not in STAGES:
            raise ValueError(f"stage must be one of {', '.join(STAGES)}")
        if idea.kind == "hypothesis":
            if idea.lifecycle is not None:
                raise ValueError("a hypothesis has a stage, not a lifecycle")
        elif idea.lifecycle not in LIFECYCLES:
            raise ValueError(f"lifecycle must be one of {', '.join(LIFECYCLES)}")
        if not idea.title.strip():
            raise ValueError("an idea needs a title")
        if idea.kind != "hypothesis" and not idea.universe.strip():
            raise ValueError("a strategy or factor needs a universe")
        if idea.model_tier is not None:
            ModelTier(idea.model_tier)
        ValidationStatus(idea.validation_status)
        _clip_check("title", idea.title, "title_chars")
        for name in TEXT_FIELDS:
            value = getattr(idea, name)
            if value:
                _clip_check(name, value, "field_chars")
        _refuse_secret(
            "the idea",
            "\n".join(str(getattr(idea, name) or "") for name in TEXT_FIELDS)
            + "\n" + " ".join(idea.instruments + idea.data_sources),
        )

    def _check_unique_name(self, idea: Idea) -> None:
        if idea.kind == "hypothesis":
            return
        for other in self.list_ideas(universe=idea.universe):
            if other.idea_id != idea.idea_id and other.kind != "hypothesis" and other.title == idea.title:
                raise ValueError(f"artifact '{idea.title}' already exists in universe '{idea.universe}'")

    def create_idea(
        self,
        project_id: str,
        *,
        kind: str,
        title: str,
        source: str = "agent",
        session_id: str | None = None,
        turn_id: str | None = None,
        idea_id: str | None = None,
        imported: bool = False,
        **values: Any,
    ) -> Idea:
        """Create an idea inside a project.

        Args:
            project_id: Owning project.
            kind: hypothesis, strategy or factor.
            title: Title (the SDM name for strategies and factors).
            source: Author.
            session_id: Session that created it.
            turn_id: Turn that created it.
            idea_id: Explicit id (importer only); a fresh one when None.
            imported: The record comes from an old store that already enforced
                the validation-status order, so its status is taken as is.
            **values: Other :class:`Idea` fields.

        Returns:
            The new idea.

        Raises:
            KeyError: If the project does not exist.
            ValueError: For an invalid field, a duplicate SDM name or a
                validation status that skips VALIDATED.
            ProjectRefused: For a secret or an over-long field.
        """
        _check_source(source)
        if self.get_project(project_id) is None:
            raise KeyError(f"project not found: {project_id}")
        for forbidden in ("project_id", "created_at", "updated_at"):
            values.pop(forbidden, None)
        if kind != "hypothesis":
            values.setdefault("lifecycle", ArtifactStatus.CREATED.value)
        status = values.get("validation_status", ValidationStatus.UNVALIDATED.value)
        if not imported:
            validate_validation_status_transition(ValidationStatus.UNVALIDATED, ValidationStatus(status))
        with self._root_lock():
            if idea_id is None:
                while True:
                    idea_id = ids.new_id("idea")
                    if self.find_idea_path(idea_id) is None:
                        break
            elif self.find_idea_path(idea_id) is not None:
                raise ValueError(f"idea already exists: {idea_id}")
            stamp = values.pop("stamp", None) or now_iso()
            idea = Idea.from_dict({
                **values,
                "idea_id": idea_id,
                "project_id": project_id,
                "kind": kind,
                "title": (title or "").strip(),
                "source": source,
                "session_id": session_id,
                "turn_id": turn_id,
                "created_at": stamp,
                "updated_at": stamp,
            })
            self._validate_idea(idea)
            self._check_unique_name(idea)
            with self._project_lock(project_id):
                self._write_idea(idea)
        return idea

    def update_idea(self, idea_id: str, *, source: str = "agent", **changes: Any) -> Idea:
        """Change an idea's fields; kind, project and lifecycle are fixed here.

        Args:
            idea_id: Idea id.
            source: Author of the change.
            **changes: :class:`Idea` fields to set.

        Returns:
            The updated idea.

        Raises:
            KeyError: If the idea does not exist.
            ValueError: For an invalid or fixed field.
            ProjectRefused: For a user-owned idea, a secret or an over-long field.
        """
        _check_source(source)
        for fixed in ("idea_id", "project_id", "kind", "lifecycle", "source", "created_at", "legacy_ids"):
            if fixed in changes:
                raise ValueError(f"{fixed} cannot be changed with update_idea")
        current = self.get_idea(idea_id)
        if current is None:
            raise KeyError(f"idea not found: {idea_id}")
        with self._root_lock(), self._project_lock(current.project_id):
            current = self.get_idea(idea_id)
            assert current is not None
            _owner_check(current.source, source, "this idea")
            if "validation_status" in changes:
                validate_validation_status_transition(
                    ValidationStatus(current.validation_status), ValidationStatus(changes["validation_status"])
                )
            for name in ("data_sources", "skills", "instruments", "theme", "columns_required"):
                if name in changes:
                    changes[name] = tuple(str(v) for v in changes[name] or ())
            idea = replace(current, **changes, updated_at=now_iso())
            self._validate_idea(idea)
            self._check_unique_name(idea)
            self._write_idea(idea)
            return idea

    def set_lifecycle(self, idea_id: str, lifecycle: str, *, reason: str | None = None, source: str = "agent") -> Idea:
        """Move a strategy or factor idea to another lifecycle state.

        ``disabled_at`` is set on DISABLED and cleared when leaving it, as the
        SDM store did.

        Args:
            idea_id: Idea id.
            lifecycle: Target state.
            reason: Why (kept for DISABLED).
            source: Author of the change.

        Returns:
            The updated idea.

        Raises:
            KeyError: If the idea does not exist.
            ValueError: For a hypothesis or an unknown state.
            ProjectRefused: For a user-owned idea changed by another source.
        """
        status = ArtifactStatus(lifecycle)
        current = self.get_idea(idea_id)
        if current is None:
            raise KeyError(f"idea not found: {idea_id}")
        with self._project_lock(current.project_id):
            current = self.get_idea(idea_id)
            assert current is not None
            if current.kind == "hypothesis":
                raise ValueError("a hypothesis has a stage, not a lifecycle")
            _owner_check(current.source, source, "this idea")
            stamp = now_iso()
            if status is ArtifactStatus.DISABLED:
                if reason:
                    _refuse_secret("the reason", reason)
                disabled_at, disabled_reason = stamp, reason if reason is not None else current.disabled_reason
            elif current.lifecycle == ArtifactStatus.DISABLED.value:
                disabled_at, disabled_reason = None, None
            else:
                disabled_at, disabled_reason = current.disabled_at, current.disabled_reason
            idea = replace(current, lifecycle=status.value, disabled_at=disabled_at,
                           disabled_reason=disabled_reason, updated_at=stamp)
            self._write_idea(idea)
            return idea

    def replace_idea(self, idea: Idea, *, source: str = "agent") -> Idea:
        """Write a whole idea record, as SDM's ``update_artifact`` did.

        Args:
            idea: Full record; its id must exist.
            source: Who writes it; a user-owned idea takes only ``user``.

        Returns:
            The stored record.

        Raises:
            KeyError: If the idea does not exist.
            ValueError: For an invalid field or a skipped validation step.
            ProjectRefused: For a user-owned idea written by another source.
        """
        _check_source(source)
        current = self.get_idea(idea.idea_id)
        if current is None:
            raise KeyError(f"idea not found: {idea.idea_id}")
        _owner_check(current.source, source, "this idea")
        with self._root_lock(), self._project_lock(current.project_id):
            validate_validation_status_transition(
                ValidationStatus(current.validation_status), ValidationStatus(idea.validation_status)
            )
            idea = replace(idea, project_id=current.project_id, kind=current.kind, source=current.source,
                           created_at=current.created_at, legacy_ids=current.legacy_ids, updated_at=now_iso())
            self._validate_idea(idea)
            self._check_unique_name(idea)
            self._write_idea(idea)
            return idea

    # -- benches and decay ------------------------------------------------------

    def _bench_path(self, idea: Idea) -> Path:
        return self.project_dir(idea.project_id) / "ideas" / f"{idea.idea_id}.benches.jsonl"

    def _decay_path(self, idea: Idea) -> Path:
        return self.project_dir(idea.project_id) / "ideas" / f"{idea.idea_id}.decay.jsonl"

    @staticmethod
    def _bench_key(values: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(values.get(name) for name in (*_BENCH_WINDOW, *_BENCH_METRICS))

    def record_bench(self, result: BenchResult, *, once: bool = False) -> int | None:
        """Append a bench result to an idea.

        With ``once``, a measurement already stored for the idea — same train
        and test windows, same metrics — is not stored again, whatever its run
        directory, bench type or category (``has_bench_result`` semantics), so
        a copied run is never a second reading.

        Args:
            result: Bench result; ``artifact_id`` names the idea.
            once: Skip a duplicate measurement.

        Returns:
            The bench row id, or None for a skipped duplicate.

        Raises:
            KeyError: If the idea does not exist.
            ValueError: For an unknown bench type or a hypothesis idea.
        """
        idea = self.get_idea(result.artifact_id)
        if idea is None:
            raise KeyError(f"idea not found: {result.artifact_id}")
        if idea.kind == "hypothesis":
            raise ValueError("benches are recorded on strategies and factors")
        if result.bench_type not in BENCH_TYPES:
            raise ValueError(f"bench_type must be one of {', '.join(BENCH_TYPES)}")
        with self._project_lock(idea.project_id):
            path = self._bench_path(idea)
            rows = read_jsonl(path)
            values = {name: _no_nan(getattr(result, name)) for name in (*_BENCH_WINDOW, *_BENCH_METRICS)}
            if once and any(self._bench_key(row) == self._bench_key(values) for row in rows):
                return None
            row_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            append_jsonl(path, {
                "id": row_id,
                "bench_type": result.bench_type,
                "category": result.category.value if result.category else None,
                **values,
                "run_ref": to_ref(result.run_dir).to_dict() if result.run_dir else None,
                "created_at": result.created_at or now_iso(),
            }, allow_nan=True)
            return row_id

    def has_bench_result(self, result: BenchResult) -> bool:
        """Whether the idea already holds this measurement (windows + metrics).

        Args:
            result: Candidate measurement.

        Returns:
            True when an identical measurement is stored.
        """
        idea = self.get_idea(result.artifact_id)
        if idea is None:
            return False
        values = {name: _no_nan(getattr(result, name)) for name in (*_BENCH_WINDOW, *_BENCH_METRICS)}
        return any(self._bench_key(row) == self._bench_key(values) for row in read_jsonl(self._bench_path(idea)))

    def benches(self, idea_id: str, *, limit: int = 50, bench_types: Sequence[str] | None = None) -> list[BenchResult]:
        """Return an idea's bench results, newest first.

        Args:
            idea_id: Idea id.
            limit: Maximum rows, applied after the type filter.
            bench_types: Only these bench types when given.

        Returns:
            Bench results with ``run_dir`` resolved under today's roots.
        """
        idea = self.get_idea(idea_id)
        if idea is None:
            return []
        if bench_types is not None and not list(bench_types):
            return []
        rows = read_jsonl(self._bench_path(idea))
        if bench_types is not None:
            rows = [row for row in rows if row.get("bench_type") in set(bench_types)]
        rows.sort(key=lambda row: (row.get("created_at", ""), int(row.get("id", 0))), reverse=True)
        return [self._bench_from_row(idea_id, row) for row in rows[:limit]]

    @staticmethod
    def _bench_from_row(idea_id: str, row: dict[str, Any]) -> BenchResult:
        from .runrefs import resolve

        run_dir = None
        if row.get("run_ref"):
            try:
                run_dir = str(resolve(RunRef.from_dict(row["run_ref"])))
            except ValueError:
                run_dir = None
        return BenchResult(
            id=int(row["id"]),
            artifact_id=idea_id,
            bench_type=row.get("bench_type", "manual"),
            category=BenchCategory(row["category"]) if row.get("category") else None,
            run_dir=run_dir,
            created_at=row.get("created_at", ""),
            **{name: row.get(name) for name in (*_BENCH_WINDOW, *_BENCH_METRICS)},
        )

    def record_decay(self, snapshot: DecaySnapshot, *, once: bool = False) -> int | None:
        """Append a decay snapshot to an idea.

        Args:
            snapshot: Snapshot; ``artifact_id`` names the idea.
            once: Skip a snapshot identical to a stored one, timestamp
                included (the importer's re-run).

        Returns:
            The snapshot row id, or None for a skipped duplicate.

        Raises:
            KeyError: If the idea does not exist.
        """
        idea = self.get_idea(snapshot.artifact_id)
        if idea is None:
            raise KeyError(f"idea not found: {snapshot.artifact_id}")
        with self._project_lock(idea.project_id):
            path = self._decay_path(idea)
            rows = read_jsonl(path)
            record = {
                "rolling_ic_mean": _no_nan(snapshot.rolling_ic_mean),
                "rolling_ir": _no_nan(snapshot.rolling_ir),
                "baseline_ic_mean": _no_nan(snapshot.baseline_ic_mean),
                "ic_ratio": _no_nan(snapshot.ic_ratio),
                "decay_signal": snapshot.decay_signal.value if snapshot.decay_signal else None,
                "consecutive_warnings": snapshot.consecutive_warnings,
                "detail": snapshot.detail,
                "created_at": snapshot.created_at or now_iso(),
            }
            if once and any({k: row.get(k) for k in record} == record for row in rows):
                return None
            row_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            append_jsonl(path, {"id": row_id, **record}, allow_nan=True)
            return row_id

    def decay_history(self, idea_id: str, *, limit: int = 20) -> list[DecaySnapshot]:
        """Return an idea's decay snapshots, newest first.

        Args:
            idea_id: Idea id.
            limit: Maximum rows.

        Returns:
            Snapshots.
        """
        idea = self.get_idea(idea_id)
        if idea is None:
            return []
        rows = read_jsonl(self._decay_path(idea))
        rows.sort(key=lambda row: (row.get("created_at", ""), int(row.get("id", 0))), reverse=True)
        return [
            DecaySnapshot(
                id=int(row["id"]),
                artifact_id=idea_id,
                rolling_ic_mean=row.get("rolling_ic_mean"),
                rolling_ir=row.get("rolling_ir"),
                baseline_ic_mean=row.get("baseline_ic_mean"),
                ic_ratio=row.get("ic_ratio"),
                decay_signal=DecaySignal(row["decay_signal"]) if row.get("decay_signal") else None,
                consecutive_warnings=int(row.get("consecutive_warnings") or 0),
                detail=row.get("detail"),
                created_at=row.get("created_at", ""),
            )
            for row in rows[:limit]
        ]

    # -- notes ------------------------------------------------------------------

    def note_project(self, note_id: str) -> str | None:
        """Return the project holding a note, found on disk.

        Args:
            note_id: Note id.

        Returns:
            The project id, or None.
        """
        note_id = ids.check_id(note_id, "note")
        matches = [p for p in self.root.glob(f"prj_*/notes/{note_id}") if p.is_dir()]
        return matches[0].parent.parent.name if matches else None

    def revisions(self, note_id: str) -> list[NoteRevision]:
        """Return every revision of a note, oldest first.

        Args:
            note_id: Note id.

        Returns:
            Revisions; empty when the note does not exist.
        """
        project_id = self.note_project(note_id)
        if project_id is None:
            return []
        out: list[NoteRevision] = []
        for path in self._note_dir(project_id, note_id).iterdir():
            if _REVISION_FILE_RE.match(path.name):
                meta, body = read_entry(path)
                meta["evidence"] = tuple(meta.get("evidence") or ())
                meta.setdefault("previous_revision_id", None)
                out.append(NoteRevision(**{**meta, "content": body}))
        return sorted(out, key=lambda r: r.revision_number)

    def latest_revision(self, note_id: str) -> NoteRevision | None:
        """Return a note's newest revision.

        Args:
            note_id: Note id.

        Returns:
            The revision, or None.
        """
        revisions = self.revisions(note_id)
        return revisions[-1] if revisions else None

    def get_revision(self, revision_id: str) -> NoteRevision | None:
        """Return one revision by its ``<note id>_r<n>`` id.

        Args:
            revision_id: Revision id.

        Returns:
            The revision, or None.
        """
        match = _REVISION_RE.match(str(revision_id or "").strip())
        if not match:
            return None
        number = int(match.group(2))
        return next((r for r in self.revisions(match.group(1)) if r.revision_number == number), None)

    def list_notes(self, project_id: str | None = None) -> list[NoteRevision]:
        """Return the latest revision of every note, newest first.

        Args:
            project_id: Limit to one project.

        Returns:
            Latest revisions.
        """
        pattern = f"{ids.check_id(project_id, 'prj')}/notes/note_*" if project_id else "prj_*/notes/note_*"
        latest = [self.latest_revision(p.name) for p in self.root.glob(pattern) if ids.kind_of(p.name) == "note"]
        return sorted((r for r in latest if r), key=lambda r: (r.created_at, r.revision_id), reverse=True)

    def save_note(
        self,
        *,
        content: str,
        data_as_of: str,
        project_id: str | None = None,
        note_id: str | None = None,
        subject: str | None = None,
        universe: str | None = None,
        evidence: list[dict[str, Any]] | None = None,
        verification_status: str | None = None,
        completeness: str | None = None,
        schema: str | None = None,
        idea_id: str | None = None,
        goal_id: str | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
        turn_id: str | None = None,
        source: str = "agent",
    ) -> tuple[NoteRevision, bool]:
        """Create a note or append a revision; an identical save is idempotent.

        The rules are the research-artifact store's: a revision keeps the
        series' subject and universe; omitted evidence and links carry
        forward; a changed revision falls back to ``unverified`` unless a
        status is given; a save whose content and provenance match any stored
        revision returns that revision instead of adding one.

        Args:
            content: Note body, stored verbatim.
            data_as_of: Date the data is as of.
            project_id: Owning project (required for a new note).
            note_id: Existing note to revise; None creates one.
            subject: Subject (required for a new note).
            universe: Universe.
            evidence: Evidence records (JSON objects).
            verification_status: Verification state.
            completeness: Completeness state.
            schema: Content schema, e.g. ``financial-facts/v1`` (validated).
            idea_id: Linked idea.
            goal_id: Linked goal.
            session_id: Session that saved it.
            run_id: Linked run id.
            turn_id: Turn that saved it.
            source: Author.

        Returns:
            The revision and whether it was newly created.

        Raises:
            KeyError: For an unknown project, note or idea.
            ValueError: For a missing field, a changed subject/universe or an
                invalid financial-facts document.
            ProjectRefused: For a secret, an over-long note or a user-owned note.
        """
        from src.projects.financial_facts import decode_financial_facts

        _check_source(source)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content is required")
        if not isinstance(data_as_of, str) or not data_as_of.strip():
            raise ValueError("data_as_of is required")
        data_as_of = data_as_of.strip()
        content = content.strip()
        _clip_check("the note", content, "note_chars")
        if note_id is not None:
            project_id = self.note_project(note_id)
            if project_id is None:
                raise KeyError(f"note not found: {note_id}")
        elif project_id is None or self.get_project(project_id) is None:
            raise KeyError(f"project not found: {project_id}")
        if idea_id is not None and self.get_idea(idea_id) is None:
            raise KeyError(f"idea not found: {idea_id}")
        with self._project_lock(project_id):
            history = self.revisions(note_id) if note_id else []
            latest = history[-1] if history else None
            if latest is None:
                subject = _clip_check("subject", (subject or "").strip(), "title_chars")
                if not subject:
                    raise ValueError("subject is required")
                universe = (universe or "").strip()
                evidence = list(evidence or [])
                verification_status = verification_status or "unverified"
                completeness = completeness or "complete"
            else:
                subject = (subject if subject is not None else latest.subject).strip()
                universe = latest.universe if universe is None else universe.strip()
                if subject != latest.subject or universe != latest.universe:
                    raise ValueError("a revision must preserve the note subject and universe")
                schema = schema if schema is not None else latest.schema
                evidence = list(latest.evidence) if evidence is None else list(evidence)
                unchanged = (
                    content == latest.content
                    and data_as_of == latest.data_as_of
                    and evidence == list(latest.evidence)
                    and schema == latest.schema
                    and all(
                        value is None or value == getattr(latest, key)
                        for key, value in (("idea_id", idea_id), ("goal_id", goal_id),
                                           ("session_id", session_id), ("run_id", run_id))
                    )
                )
                verification_status = verification_status or (latest.verification_status if unchanged else "unverified")
                completeness = completeness or latest.completeness
                idea_id = idea_id or latest.idea_id
                goal_id = goal_id or latest.goal_id
                session_id = session_id or latest.session_id
                run_id = run_id or latest.run_id
                if unchanged and verification_status == latest.verification_status and completeness == latest.completeness:
                    return latest, False
            if any(not isinstance(item, dict) for item in evidence):
                raise ValueError("evidence must contain JSON objects")
            if schema == FINANCIAL_FACTS_SCHEMA:
                decode_financial_facts(content)
            elif schema is not None:
                raise ValueError(f"unknown note schema: {schema!r}")
            _refuse_secret("the note", f"{subject}\n{universe}\n{content}\n{canonical_json(evidence)}")
            provenance = {
                "subject": subject,
                "universe": universe,
                "data_as_of": data_as_of,
                "evidence": evidence,
                "verification_status": verification_status,
                "completeness": completeness,
                "schema": schema,
                "idea_id": idea_id,
                "goal_id": goal_id,
                "session_id": session_id,
                "run_id": run_id,
            }
            if latest is None:
                note_id = ids.new_id("note")
            assert note_id is not None
            content_hash, provenance_hash, identity_hash = note_hashes(note_id, content, provenance)
            candidates = history if latest is not None else [
                revision for note in self.list_notes(project_id) for revision in self.revisions(note.note_id)
            ]
            # Compared by field, not hash: an imported revision keeps the old
            # store's provenance hash, computed over other keys.
            for revision in candidates:
                if revision.content == content and _provenance_of(revision) == provenance:
                    return revision, False
            if latest is not None:
                _owner_check(latest.source, source, "this note")
            number = (latest.revision_number + 1) if latest else 1
            revision = NoteRevision(
                revision_id=f"{note_id}_r{number}",
                note_id=note_id,
                project_id=project_id,
                revision_number=number,
                previous_revision_id=latest.revision_id if latest else None,
                subject=subject,
                universe=universe,
                content=content,
                content_hash=content_hash,
                provenance_hash=provenance_hash,
                identity_hash=identity_hash,
                data_as_of=data_as_of,
                created_at=now_iso(),
                evidence=tuple(evidence),
                verification_status=verification_status,
                completeness=completeness,
                schema=schema,
                idea_id=idea_id,
                goal_id=goal_id,
                session_id=session_id,
                run_id=run_id,
                turn_id=turn_id,
                source=source,
            )
            self._write_revision(revision)
            return revision, True

    def export_note(self, note_id: str, format: str = "json", *, from_revision: int | None = None,
                    to_revision: int | None = None) -> "NoteExport":
        """Render a whole note, or a from/to range of its revisions.

        Args:
            note_id: Note id.
            format: ``json`` or ``markdown``.
            from_revision: First revision number to include.
            to_revision: Last revision number to include.

        Returns:
            The export.

        Raises:
            KeyError: If the note or the range is empty.
            ValueError: For an unknown format.
        """
        from .notes_export import render_series

        revisions = [
            r for r in self.revisions(note_id)
            if (from_revision is None or r.revision_number >= from_revision)
            and (to_revision is None or r.revision_number <= to_revision)
        ]
        return render_series(note_id, revisions, format)

    def compare_revisions(self, note_id: str, from_revision_id: str, to_revision_id: str) -> dict[str, Any]:
        """Compare two revisions of the same note.

        Args:
            note_id: Note id.
            from_revision_id: Older revision id.
            to_revision_id: Newer revision id.

        Returns:
            The comparison (content diff, evidence changes, metadata changes).

        Raises:
            KeyError: If either revision is not in the note.
        """
        from src.projects.note_compare import compare_revisions

        old, new = self.get_revision(from_revision_id), self.get_revision(to_revision_id)
        if old is None or new is None or old.note_id != note_id or new.note_id != note_id:
            raise KeyError(f"revision not found in note: {note_id}")
        return compare_revisions(old, new)

    def export_comparison(self, note_id: str, from_revision_id: str, to_revision_id: str,
                          format: str = "json") -> "NoteExport":
        """Render a comparison of two revisions as Markdown or JSON.

        Args:
            note_id: Note id.
            from_revision_id: Older revision id.
            to_revision_id: Newer revision id.
            format: ``json`` or ``markdown``.

        Returns:
            The rendered comparison.

        Raises:
            KeyError: If either revision is not in the note.
            ValueError: For an unknown format.
        """
        from .notes_export import render_comparison_export

        return render_comparison_export(self.compare_revisions(note_id, from_revision_id, to_revision_id), format)

    def _write_revision(self, revision: NoteRevision) -> None:
        meta = revision.to_dict()
        meta.pop("evidence_missing")
        body = meta.pop("content")
        path = self._note_dir(revision.project_id, revision.note_id) / f"r{revision.revision_number:04d}.md"
        if path.exists():
            raise ValueError(f"revision already exists: {revision.revision_id}")
        write_atomic(path, render_entry(meta, body))
        self._indexed(self.index.put_note, revision)

    def verify_revision(self, revision: NoteRevision) -> bool:
        """Recompute a revision's three hashes from its stored inputs.

        An imported revision is checked against its verbatim
        ``legacy_provenance`` inputs and original series id; a native one
        against its own fields.

        Args:
            revision: Stored revision.

        Returns:
            True when all three hashes match.
        """
        if revision.legacy_provenance:
            legacy = revision.legacy_provenance
            expected = note_hashes(legacy["artifact_id"], revision.content, legacy["inputs"])
            stored = (legacy["content_hash"], legacy["provenance_hash"], legacy["identity_hash"])
        else:
            provenance = {
                "subject": revision.subject, "universe": revision.universe, "data_as_of": revision.data_as_of,
                "evidence": list(revision.evidence), "verification_status": revision.verification_status,
                "completeness": revision.completeness, "schema": revision.schema, "idea_id": revision.idea_id,
                "goal_id": revision.goal_id, "session_id": revision.session_id, "run_id": revision.run_id,
            }
            expected = note_hashes(revision.note_id, revision.content, provenance)
            stored = (revision.content_hash, revision.provenance_hash, revision.identity_hash)
        return expected == stored

    # -- links ------------------------------------------------------------------

    def edges(self, project_id: str, *, kind: str | None = None, src: str | None = None, include_stale: bool = True) -> list[Edge]:
        """Return a project's edges with later updates folded in.

        Args:
            project_id: Project id.
            kind: Edge kind filter.
            src: Source id filter.
            include_stale: Keep edges marked stale.

        Returns:
            Edges in creation order.
        """
        edges: dict[str, Edge] = {}
        for record in read_jsonl(self._links_path(project_id)):
            op = record.pop("op", "add")
            if op == "add":
                edges[record["edge_id"]] = Edge(**record)
            elif op == "stale" and record.get("edge_id") in edges:
                edges[record["edge_id"]] = replace(edges[record["edge_id"]], stale=True)
        out = [
            e for e in edges.values()
            if (kind is None or e.kind == kind) and (src is None or e.src == src) and (include_stale or not e.stale)
        ]
        return out

    def add_edge(
        self,
        project_id: str,
        *,
        kind: str,
        src: str,
        dst: Any,
        attrs: dict[str, Any] | None = None,
        source: str = "agent",
        session_id: str | None = None,
        turn_id: str | None = None,
    ) -> tuple[Edge, bool]:
        """Add an edge unless the same (kind, src, dst) edge is live already.

        Args:
            project_id: Project holding the edge.
            kind: One of the edge kinds.
            src: Starting entry id (project, idea or note).
            dst: Target id, symbol, goal id or run-reference dict.
            attrs: Kind-specific payload.
            source: Author.
            session_id: Session that made the link.
            turn_id: Turn that made the link.

        Returns:
            The edge and whether it was added.

        Raises:
            KeyError: If the project does not exist.
            ValueError: For an unknown kind.
        """
        _check_source(source)
        if kind not in EDGE_KINDS:
            raise ValueError(f"edge kind must be one of {', '.join(EDGE_KINDS)}")
        if self.get_project(project_id) is None:
            raise KeyError(f"project not found: {project_id}")
        with self._project_lock(project_id):
            for edge in self.edges(project_id, kind=kind, src=src, include_stale=False):
                if edge.dst == dst:
                    return edge, False
            edge = Edge(
                edge_id=f"edge_{hashlib.sha256(f'{project_id}:{kind}:{src}:{canonical_json(dst)}:{now_iso()}'.encode()).hexdigest()[:16]}",
                kind=kind,
                src=src,
                dst=dst,
                attrs=dict(attrs or {}),
                source=source,
                session_id=session_id,
                turn_id=turn_id,
                created_at=now_iso(),
            )
            append_jsonl(self._links_path(project_id), {"op": "add", **edge.to_dict()})
            self._indexed(self.index.put_edge, project_id, edge)
            return edge, True

    def mark_goals_stale(self, goal_ids: Iterable[str]) -> int:
        """Mark the live edges that point at deleted goals as stale.

        Deleting a session deletes its goals and nothing else: the runs, notes
        and theses it linked stay, and so do their edges.

        Args:
            goal_ids: The deleted goals.

        Returns:
            How many edges were marked.
        """
        gone = {goal_id for goal_id in goal_ids if goal_id}
        if not gone:
            return 0
        count = 0
        for project in self.list_projects():
            with self._project_lock(project.project_id):
                for edge in self.edges(project.project_id, include_stale=False):
                    if edge.src in gone or (isinstance(edge.dst, str) and edge.dst in gone):
                        append_jsonl(self._links_path(project.project_id), {"op": "stale", "edge_id": edge.edge_id})
                        self._indexed(self.index.put_edge, project.project_id, replace(edge, stale=True))
                        count += 1
        return count

    def projects_for_run(self, run_dir: str | Path) -> list[str]:
        """Return the projects that link this run.

        Args:
            run_dir: Run directory.

        Returns:
            Project ids.
        """
        ref = to_ref(run_dir)
        self._repair_index()
        return self.index.projects_for_run(ref.root, ref.path)

    def search(self, table: str, *, query: str = "", filters: dict[str, Any] | None = None,
               limit: int | None = None, offset: int = 0) -> list[dict[str, Any]]:
        """Search projects, ideas or notes through the index.

        Args:
            table: ``projects``, ``ideas`` or ``notes``.
            query: Substring matched against the table's text columns.
            filters: Column → value; empty values are ignored.
            limit: Maximum rows; ``search_results`` from projects.yaml when
                None, never above ``max_search_results``.
            offset: Rows to skip.

        Returns:
            Matching rows, newest first.

        Raises:
            ValueError: For an unknown table or filter column.
        """
        self._repair_index()
        wanted = _limit("search_results") if limit is None else int(limit)
        wanted = max(1, min(wanted, _limit("max_search_results")))
        return self.index.search(table, query=query, filters=filters, limit=wanted, offset=max(0, int(offset)))

    def _repair_index(self) -> None:
        """Rebuild an index a failed write marked stale, before reading it."""
        if self._stale_marker.exists():
            try:
                self.rebuild_index()
            except sqlite3.Error as exc:
                logger.warning("project index rebuild failed, serving the stale index: %s", exc)

    # -- index ------------------------------------------------------------------

    def rebuild_index(self) -> dict[str, int]:
        """Recreate the index from the files.

        Returns:
            Counts of indexed projects, ideas, notes and edges.
        """
        with self._root_lock():
            self._stale_marker.unlink(missing_ok=True)
            self.index.clear()
            counts = {"projects": 0, "ideas": 0, "notes": 0, "edges": 0}
            for project in self.list_projects():
                # Each project's lock keeps a concurrent save from being
                # overwritten by the older state read here.
                with self._project_lock(project.project_id):
                    project = self.get_project(project.project_id) or project
                    self.index.put_project(project)
                    counts["projects"] += 1
                    for idea in self.list_ideas(project_id=project.project_id):
                        self.index.put_idea(idea)
                        counts["ideas"] += 1
                    for revision in self.list_notes(project.project_id):
                        self.index.put_note(revision)
                        counts["notes"] += 1
                    for edge in self.edges(project.project_id):
                        self.index.put_edge(project.project_id, edge)
                        counts["edges"] += 1
            return counts
