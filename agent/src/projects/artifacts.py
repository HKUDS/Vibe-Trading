"""SDM's store interface over strategy and factor ideas.

The decay evaluator, the adaptation gates and backtest bench recording were
written against the SDM artifact-store interface. This adapter serves that interface
from the project store, so that code keeps its behaviour while the SDM SQLite
store goes away. An artifact id here is an idea id.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySnapshot,
    ValidationStatus,
    validate_validation_status_transition,
)

from . import ids
from .models import artifact_fields, idea_to_artifact
from .runrefs import RunRef, resolve, to_ref
from .store import ProjectStore


def binding_to_stored(binding: dict[str, Any]) -> dict[str, Any]:
    """Store an adaptation contract with its run as a root-relative reference.

    Args:
        binding: Contract with an absolute ``run_dir``.

    Returns:
        The contract with ``run_ref`` in place of ``run_dir``.
    """
    stored = dict(binding)
    if stored.get("run_dir"):
        stored["run_ref"] = to_ref(stored.pop("run_dir")).to_dict()
    return stored


def binding_from_stored(stored: dict[str, Any]) -> dict[str, Any]:
    """Resolve a stored contract back to the absolute ``run_dir`` the gates compare.

    Args:
        stored: Contract as kept on the ``derived_from`` edge.

    Returns:
        The contract with ``run_dir`` resolved under today's roots.
    """
    binding = dict(stored)
    if binding.get("run_ref"):
        binding["run_dir"] = str(resolve(RunRef.from_dict(binding.pop("run_ref"))))
    return binding


class IdeaArtifacts:
    """The SDM artifact-store interface backed by a :class:`ProjectStore`."""

    def __init__(self, store: ProjectStore, *, source: str = "agent", session_id: str | None = None,
                 turn_id: str | None = None, project_id: str | None = None) -> None:
        """Bind the adapter to a store and an author.

        Args:
            store: Project store.
            source: Author recorded on new and changed ideas.
            session_id: Session recorded on new ideas.
            turn_id: Turn recorded on new ideas.
            project_id: Project a new, underived idea goes to when
                :meth:`register_artifact` names none.
        """
        self.store = store
        self.project_id = project_id
        self.source = source
        self.session_id = session_id
        self.turn_id = turn_id

    def register_artifact(self, artifact: Artifact, *, adaptation_binding: dict | None = None,
                          project_id: str | None = None) -> str:
        """Create a strategy or factor idea from an SDM artifact.

        Args:
            artifact: Artifact to register; ``id`` is ignored unless it is an idea id.
            adaptation_binding: Prepared run contract of an adapted child,
                stored on its ``derived_from`` edge.
            project_id: Owning project; defaults to the parent's project for
                an adapted child.

        Returns:
            The new idea id.

        Raises:
            ValueError: Without a project, for a binding without a parent, or
                for a duplicate (name, universe).
        """
        if project_id is None and artifact.derived_from:
            parent = self.store.get_idea(artifact.derived_from)
            project_id = parent.project_id if parent else None
        if project_id is None:
            project_id = self.project_id
        if project_id is None:
            raise ValueError("a strategy or factor must be registered inside a project")
        if adaptation_binding is not None and not artifact.derived_from:
            raise ValueError("an adaptation binding needs the parent idea")
        values = artifact_fields(artifact)
        kind = values.pop("kind")
        title = values.pop("title")
        idea = self.store.create_idea(
            project_id,
            kind=kind,
            title=title,
            source=self.source,
            session_id=self.session_id,
            turn_id=self.turn_id,
            idea_id=artifact.id if ids.kind_of(artifact.id) == "idea" else None,
            **values,
        )
        if artifact.derived_from:
            self.store.add_edge(
                project_id,
                kind="derived_from",
                src=idea.idea_id,
                dst=artifact.derived_from,
                attrs={"contract": binding_to_stored(adaptation_binding)} if adaptation_binding is not None else {},
                source=self.source,
                session_id=self.session_id,
                turn_id=self.turn_id,
            )
        return idea.idea_id

    def get_artifact(self, artifact_id: str) -> Artifact | None:
        """Return a strategy or factor idea as an artifact.

        Args:
            artifact_id: Idea id.

        Returns:
            The artifact, or None for a hypothesis or an unknown id.
        """
        if ids.kind_of(artifact_id) != "idea":
            return None
        idea = self.store.get_idea(artifact_id)
        if idea is None or idea.kind == "hypothesis":
            return None
        return idea_to_artifact(idea)

    def get_adaptation_binding(self, artifact_id: str) -> dict | None:
        """Return the run contract of an adapted idea.

        Args:
            artifact_id: Idea id of the adapted child.

        Returns:
            The contract with ``run_dir`` resolved, or None.
        """
        idea = self.store.get_idea(artifact_id) if ids.kind_of(artifact_id) == "idea" else None
        if idea is None:
            return None
        for edge in self.store.edges(idea.project_id, kind="derived_from", src=artifact_id):
            if "contract" in edge.attrs:
                return binding_from_stored(edge.attrs["contract"])
        return None

    def list_artifacts(
        self,
        *,
        type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
        universe: str | None = None,
        limit: int = 100,
    ) -> Sequence[Artifact]:
        """List strategy and factor ideas as artifacts, newest first.

        Args:
            type: Kind filter.
            status: Lifecycle filter.
            universe: Exact universe filter.
            limit: Maximum results.

        Returns:
            Matching artifacts.
        """
        ideas = self.store.list_ideas(
            kind=type.value if type else None,
            lifecycle=status.value if status else None,
            universe=universe,
        )
        return [idea_to_artifact(i) for i in ideas if i.kind != "hypothesis"][:limit]

    def update_status(self, artifact_id: str, status: ArtifactStatus, *, reason: str | None = None) -> Artifact | None:
        """Move an idea's lifecycle.

        Args:
            artifact_id: Idea id.
            status: Target state.
            reason: Why (kept for DISABLED).

        Returns:
            The updated artifact, or None when it does not exist.
        """
        if self.get_artifact(artifact_id) is None:
            return None
        return idea_to_artifact(self.store.set_lifecycle(artifact_id, status.value, reason=reason, source=self.source))

    def update_artifact(self, artifact: Artifact) -> Artifact | None:
        """Replace an idea's SDM fields.

        Args:
            artifact: Full artifact; its id names the idea.

        Returns:
            The updated artifact, or None when it does not exist.

        Raises:
            ValueError: For a validation status that skips VALIDATED.
        """
        current = self.store.get_idea(artifact.id) if ids.kind_of(artifact.id) == "idea" else None
        if current is None or current.kind == "hypothesis":
            return None
        validate_validation_status_transition(ValidationStatus(current.validation_status), artifact.validation_status)
        values: dict[str, Any] = artifact_fields(artifact)
        values.pop("kind")
        return idea_to_artifact(self.store.replace_idea(replace(current, **values), source=self.source))

    def record_bench(self, result: BenchResult) -> int:
        """Record a bench result.

        Args:
            result: Bench result for an idea.

        Returns:
            The bench row id.
        """
        row_id = self.store.record_bench(result)
        assert row_id is not None
        return row_id

    def record_bench_once(self, result: BenchResult) -> int | None:
        """Record a measurement unless the idea already holds it.

        Args:
            result: Bench result for an idea.

        Returns:
            The bench row id, or None for a duplicate.
        """
        return self.store.record_bench(result, once=True)

    def get_bench_history(self, artifact_id: str, *, limit: int = 50,
                          bench_types: Sequence[str] | None = None) -> Sequence[BenchResult]:
        """Return bench results, newest first.

        Args:
            artifact_id: Idea id.
            limit: Maximum rows.
            bench_types: Only these bench types when given.

        Returns:
            Bench results.
        """
        return self.store.benches(artifact_id, limit=limit, bench_types=bench_types)

    def has_bench_result(self, result: BenchResult) -> bool:
        """Whether this measurement is stored already.

        Args:
            result: Candidate measurement.

        Returns:
            True for a duplicate.
        """
        return self.store.has_bench_result(result)

    def record_decay_snapshot(self, snapshot: DecaySnapshot) -> int:
        """Record a decay snapshot.

        Args:
            snapshot: Snapshot for an idea.

        Returns:
            The snapshot row id.
        """
        return self.store.record_decay(snapshot)

    def get_decay_history(self, artifact_id: str, *, limit: int = 20) -> Sequence[DecaySnapshot]:
        """Return decay snapshots, newest first.

        Args:
            artifact_id: Idea id.
            limit: Maximum rows.

        Returns:
            Snapshots.
        """
        return self.store.decay_history(artifact_id, limit=limit)
