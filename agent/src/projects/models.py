"""Records of the project store: projects, ideas, note revisions and edges.

An idea is one record for what used to be a hypothesis, an SDM factor or an
SDM strategy. ``stage`` carries the hypothesis status set and ``lifecycle``
the SDM status set; they stay separate so the two meanings of "monitoring"
never meet. :func:`idea_to_artifact` / :func:`artifact_fields` let the SDM
decay evaluator and adaptation gates run unchanged against ideas.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    ModelTier,
    ValidationStatus,
)

from .runrefs import RunRef, resolve, to_ref

KINDS = ("hypothesis", "strategy", "factor")
STAGES = ("exploring", "testing", "validated", "rejected", "monitoring")
LIFECYCLES = tuple(status.value for status in ArtifactStatus)
SOURCES = ("agent", "user", "mcp")
PROJECT_STATUSES = ("active", "archived")
EDGE_KINDS = ("run", "paper", "derived_from", "thesis", "idea", "goal", "evidence_path")

ReviewLink = dict[str, str | int | bool | list[dict[str, str | int | bool | float]]]

# Idea fields that hold free text the secret check and size limits apply to.
TEXT_FIELDS = (
    "title", "thesis", "universe", "signal_definition", "invalidation_notes",
    "source_paper", "source_url", "formula_latex", "entry_rules", "exit_rules",
    "position_sizing", "developer", "owner", "validator", "approver",
    "model_version", "artifact_version", "intended_use", "limitations",
    "disabled_reason",
)


@dataclass(frozen=True)
class Project:
    """One research topic."""

    project_id: str
    name: str
    question: str = ""
    status: str = "active"
    source: str = "agent"
    session_id: str | None = None
    turn_id: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form.

        Returns:
            A JSON-compatible dict.
        """
        return asdict(self)


@dataclass(frozen=True)
class Idea:
    """A hypothesis, strategy or factor inside a project.

    Run locations are :class:`RunRef` dicts, never absolute paths.
    """

    idea_id: str
    project_id: str
    kind: str
    title: str
    universe: str = ""
    stage: str = "exploring"
    lifecycle: str | None = None
    thesis: str = ""
    signal_definition: str = ""
    data_sources: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    instruments: tuple[str, ...] = ()
    invalidation_notes: str = ""
    # SDM definition fields
    source_paper: str | None = None
    source_url: str | None = None
    formula_latex: str | None = None
    theme: tuple[str, ...] = ()
    columns_required: tuple[str, ...] = ()
    decay_horizon: int = 20
    entry_rules: str | None = None
    exit_rules: str | None = None
    position_sizing: str | None = None
    signal_engine_ref: dict[str, Any] | None = None
    run_ref: dict[str, Any] | None = None
    derived_from: str | None = None
    disabled_at: str | None = None
    disabled_reason: str | None = None
    # Governance
    developer: str | None = None
    owner: str | None = None
    validator: str | None = None
    approver: str | None = None
    model_version: str | None = None
    artifact_version: str | None = None
    model_tier: str | None = None
    intended_use: str | None = None
    limitations: str | None = None
    validation_status: str = ValidationStatus.UNVALIDATED.value
    validation_date: str | None = None
    # Provenance
    source: str = "agent"
    session_id: str | None = None
    turn_id: str | None = None
    legacy_ids: tuple[str, ...] = ()
    created_at: str = ""
    updated_at: str = ""

    @property
    def user_owned(self) -> bool:
        """Whether the user wrote this idea, so the model may not change it.

        Returns:
            True for a user-owned idea.
        """
        return self.source == "user"

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form.

        Returns:
            A JSON-compatible dict.
        """
        payload = asdict(self)
        for name in ("data_sources", "skills", "instruments", "theme", "columns_required", "legacy_ids"):
            payload[name] = list(payload[name])
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Idea":
        """Build an idea from its stored JSON form, ignoring unknown keys.

        Args:
            data: Stored mapping.

        Returns:
            The idea.
        """
        names = {f.name for f in fields(cls)}
        values = {key: value for key, value in data.items() if key in names}
        for name in ("data_sources", "skills", "instruments", "theme", "columns_required", "legacy_ids"):
            values[name] = tuple(str(v) for v in values.get(name) or ())
        return cls(**values)


def _path_or_none(ref: dict[str, Any] | None) -> str | None:
    if not ref:
        return None
    try:
        return str(resolve(RunRef.from_dict(ref)))
    except ValueError:
        return None


def idea_to_artifact(idea: Idea) -> Artifact:
    """View a strategy or factor idea as an SDM ``Artifact``.

    Args:
        idea: A ``strategy`` or ``factor`` idea.

    Returns:
        The artifact the decay evaluator and adaptation gates expect.

    Raises:
        ValueError: For a hypothesis idea, which has no SDM lifecycle.
    """
    if idea.kind == "hypothesis":
        raise ValueError(f"{idea.idea_id} is a hypothesis, not a strategy or factor")
    return Artifact(
        id=idea.idea_id,
        type=ArtifactType(idea.kind),
        name=idea.title,
        universe=idea.universe,
        source_paper=idea.source_paper,
        source_url=idea.source_url,
        formula_latex=idea.formula_latex,
        theme=idea.theme,
        columns_required=idea.columns_required,
        decay_horizon=idea.decay_horizon,
        signal_definition=idea.signal_definition or None,
        entry_rules=idea.entry_rules,
        exit_rules=idea.exit_rules,
        position_sizing=idea.position_sizing,
        signal_engine_path=_path_or_none(idea.signal_engine_ref),
        run_dir=_path_or_none(idea.run_ref),
        hypothesis_id=None,
        derived_from=idea.derived_from,
        status=ArtifactStatus(idea.lifecycle or ArtifactStatus.CREATED.value),
        created_at=idea.created_at,
        updated_at=idea.updated_at,
        disabled_at=idea.disabled_at,
        disabled_reason=idea.disabled_reason,
        developer=idea.developer,
        owner=idea.owner,
        validator=idea.validator,
        approver=idea.approver,
        model_version=idea.model_version,
        artifact_version=idea.artifact_version,
        model_tier=ModelTier(idea.model_tier) if idea.model_tier else None,
        intended_use=idea.intended_use,
        limitations=idea.limitations,
        validation_status=ValidationStatus(idea.validation_status),
        validation_date=idea.validation_date,
    )


def artifact_fields(artifact: Artifact) -> dict[str, Any]:
    """Return the idea fields an SDM ``Artifact`` carries.

    Args:
        artifact: Artifact built or changed by SDM code.

    Returns:
        Keyword values for :class:`Idea`, without id, project or provenance.
    """
    return {
        "kind": artifact.type.value,
        "title": artifact.name,
        "universe": artifact.universe,
        "lifecycle": artifact.status.value,
        "signal_definition": artifact.signal_definition or "",
        "source_paper": artifact.source_paper,
        "source_url": artifact.source_url,
        "formula_latex": artifact.formula_latex,
        "theme": tuple(artifact.theme),
        "columns_required": tuple(artifact.columns_required),
        "decay_horizon": artifact.decay_horizon,
        "entry_rules": artifact.entry_rules,
        "exit_rules": artifact.exit_rules,
        "position_sizing": artifact.position_sizing,
        "signal_engine_ref": to_ref(artifact.signal_engine_path).to_dict() if artifact.signal_engine_path else None,
        "run_ref": to_ref(artifact.run_dir).to_dict() if artifact.run_dir else None,
        "derived_from": artifact.derived_from,
        "disabled_at": artifact.disabled_at,
        "disabled_reason": artifact.disabled_reason,
        "developer": artifact.developer,
        "owner": artifact.owner,
        "validator": artifact.validator,
        "approver": artifact.approver,
        "model_version": artifact.model_version,
        "artifact_version": artifact.artifact_version,
        "model_tier": artifact.model_tier.value if artifact.model_tier else None,
        "intended_use": artifact.intended_use,
        "limitations": artifact.limitations,
        "validation_status": artifact.validation_status.value,
        "validation_date": artifact.validation_date,
    }


@dataclass(frozen=True)
class NoteRevision:
    """One immutable revision of a note.

    Attribute names follow the research-artifact revision so the existing
    comparison and export code reads either. ``legacy_provenance`` holds the
    verbatim hash inputs of an imported revision and is never rewritten.
    """

    revision_id: str
    note_id: str
    project_id: str
    revision_number: int
    previous_revision_id: str | None
    subject: str
    universe: str
    content: str
    content_hash: str
    provenance_hash: str
    identity_hash: str
    data_as_of: str
    created_at: str
    evidence: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    verification_status: str = "unverified"
    completeness: str = "complete"
    schema: str | None = None
    idea_id: str | None = None
    goal_id: str | None = None
    session_id: str | None = None
    run_id: str | None = None
    turn_id: str | None = None
    source: str = "agent"
    legacy_provenance: dict[str, Any] | None = None
    review_links: list[ReviewLink] | None = None

    @property
    def filed_reference(self) -> str | None:
        """Identify one scheduled review or owner investigation note for integrity checks.

        Returns:
            The revision ID and stored digest, or None for other notes.
        """
        investigation = (
            self.source == "user" and len(self.evidence) == 1
            and isinstance(self.evidence[0], dict) and self.evidence[0].get("kind") == "investigation"
            and self.evidence[0].get("receipt_sha256")
        )
        if self.legacy_provenance or not (investigation or self.review_links is not None and self.session_id):
            return None
        return f"{self.revision_id}@{self.identity_hash}"

    @property
    def artifact_id(self) -> str:
        """The series id, under the name the comparison code reads.

        Returns:
            The note id.
        """
        return self.note_id

    @property
    def hypothesis_id(self) -> str | None:
        """The linked idea, under the name the export code reads.

        Returns:
            The idea id, or None.
        """
        return self.idea_id

    @property
    def evidence_missing(self) -> bool:
        """Whether this revision has no evidence.

        Returns:
            True when the evidence list is empty.
        """
        return not self.evidence

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form with an explicit evidence gap flag.

        Returns:
            A JSON-compatible dict with ``evidence_missing``.
        """
        payload = asdict(self)
        payload["evidence"] = list(payload["evidence"])
        if self.review_links is None:
            payload.pop("review_links")
        payload["evidence_missing"] = self.evidence_missing
        return payload


@dataclass(frozen=True)
class Edge:
    """One relation in ``links.jsonl``.

    Attributes:
        edge_id: Stable id of the edge.
        kind: One of :data:`EDGE_KINDS`.
        src: Id of the entry the edge starts from (project, idea or note).
        dst: Target: an id, a symbol, a goal id or a run-reference dict.
        attrs: Kind-specific payload (metrics snapshot, binding contract ...).
        stale: Set when the session the edge points to was deleted.
    """

    edge_id: str
    kind: str
    src: str
    dst: Any
    attrs: dict[str, Any] = field(default_factory=dict)
    source: str = "agent"
    session_id: str | None = None
    turn_id: str | None = None
    created_at: str = ""
    stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form.

        Returns:
            A JSON-compatible dict.
        """
        return asdict(self)

