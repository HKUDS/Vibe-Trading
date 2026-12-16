"""Description-driven adaptation of strategy ideas, and its parent-evidence gate."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Protocol, Sequence

from src.projects.evidence_models import (
    DECAY_STALE,
    QUALITY_ADEQUATE,
    EvidenceRow,
    classify_decay,
)
from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    ValidationStatus,
)

class AdaptationError(ValueError):
    """Raised when a parent cannot be adapted under the Phase 3 contract."""


@dataclass(frozen=True)
class AdaptationPatch:
    """Allowed description-driven changes. Signal fields are not on this type."""

    universe: str | None = None
    name: str | None = None
    position_sizing: str | None = None


class _ArtifactStore(Protocol):
    def get_artifact(self, artifact_id: str) -> Artifact | None: ...

    def register_artifact(self, artifact: Artifact, **kwargs) -> str: ...


def adapt_artifact(parent: Artifact, patch: AdaptationPatch) -> Artifact:
    """Return a new strategy artifact derived from *parent*. Does not write.

    Args:
        parent: Strategy artifact being adapted; must have an id.
        patch: Universe / name / position-sizing changes; ``None`` fields keep the parent's value.

    Returns:
        An unsaved child artifact (empty id, ``derived_from`` set to the parent id, status CREATED,
        UNVALIDATED, no run, validator / approver / versions cleared).

    Raises:
        AdaptationError: if *parent* is not a strategy artifact, has no id, or *patch* changes
            neither universe nor name.
    """
    if parent.type is not ArtifactType.STRATEGY:
        raise AdaptationError(
            f"only strategy artifacts can be adapted; got type={parent.type.value!r}"
        )
    if not parent.id:
        raise AdaptationError("parent artifact id is required")

    new_universe = patch.universe if patch.universe is not None else parent.universe
    new_name = patch.name if patch.name is not None else parent.name
    if new_universe == parent.universe and new_name == parent.name:
        raise AdaptationError("adaptation must change universe or name")

    new_sizing = (
        patch.position_sizing if patch.position_sizing is not None else parent.position_sizing
    )
    # ``replace`` copies every field not named here, so the governance block
    # (models.py: "who built it, who owns it, who independently validated it,
    # who signed off, at what version") has to be split deliberately.
    #
    # ``developer`` / ``owner`` carry forward: the same team owns the derived
    # strategy. ``model_tier`` / ``intended_use`` / ``limitations`` describe
    # what the signal is for, which adaptation does not change.
    #
    # ``validator`` / ``approver`` do NOT. They name people who attested to
    # *this* artifact, and the child is UNVALIDATED with no run behind it —
    # carrying their names is the parent's attestation worn by something that
    # never earned it, the same inherited-provenance rule that keeps evidence
    # off the child. ``artifact_version`` / ``model_version`` go with them:
    # the child is version 1 of its own lineage, and no model has generated
    # its code yet (``run_dir`` is None until its own backtest runs).
    return replace(
        parent,
        id="",
        name=new_name,
        universe=new_universe,
        position_sizing=new_sizing,
        derived_from=parent.id,
        status=ArtifactStatus.CREATED,
        run_dir=None,
        signal_engine_path=None,
        created_at="",
        updated_at="",
        disabled_at=None,
        disabled_reason=None,
        validator=None,
        approver=None,
        artifact_version=None,
        model_version=None,
        validation_status=ValidationStatus.UNVALIDATED,
        validation_date=None,
    )


def register_adaptation(
    store: _ArtifactStore,
    parent_id: str,
    patch: AdaptationPatch,
    *,
    parent_evidence: Sequence[EvidenceRow],
    today: date,
    run_binding: dict | None = None,
) -> str:
    """Persist an adapted child through the strategy store. Returns the new id.

    ``parent_evidence`` and ``today`` are keyword-only and required so the
    Phase 3 evidence gate cannot be skipped by forgetting to call it: the
    function will not run without the inputs the gate needs. Pass the rows
    the evidence store holds for *parent_id*; an empty
    sequence is a refusal, not a bypass.

    Args:
        store: Artifact store to read the parent from and write the child to.
        parent_id: Identifier of the strategy being adapted.
        patch: Description-driven changes; signal fields are not on this type.
        parent_evidence: Evidence rows computed for *parent_id*.
        today: Reference date the decay verdict is taken against.
        run_binding: Optional prepared run contract, persisted atomically with
            the child by the SQLite store; omitted for description-only use.

    Returns:
        The new child artifact's id.

    Raises:
        AdaptationError: if the parent is missing, is not adaptable, or has
            no adequate, non-stale evidence row.
    """

    parent = store.get_artifact(parent_id)
    if parent is None:
        raise AdaptationError(f"parent artifact {parent_id!r} not found")

    if parent.status in (ArtifactStatus.DECAYED, ArtifactStatus.DISABLED):
        raise AdaptationError("a decayed or disabled parent cannot be adapted")
    if any(row.strategy_id != parent_id for row in parent_evidence):
        raise AdaptationError("evidence must belong to the parent strategy")
    if any(row.matches_definition(store) is False for row in parent_evidence):
        raise AdaptationError("Parent definition changed. Rerun and refresh its evidence before adapting.")
    blockers = parent_adaptation_blockers(parent_evidence, today)
    if blockers:
        raise AdaptationError(
            f"parent artifact {parent_id!r} cannot be adapted: " + "; ".join(blockers)
        )

    child = adapt_artifact(parent, patch)
    if run_binding is not None:
        child = replace(child, run_dir=run_binding["run_dir"],
                        signal_engine_path=str(Path(run_binding["run_dir"]) / "code/signal_engine.py"))
        return store.register_artifact(child, adaptation_binding=run_binding)
    return store.register_artifact(child)


def parent_adaptation_blockers(
    rows: Sequence[EvidenceRow], today: date
) -> tuple[str, ...]:
    """Return stable refusal reasons, or empty when adaptation may proceed.

    Allowed when at least one row is adequate and not stale. Reasons use
    ``stale-evidence:`` / ``insufficient-evidence:`` prefixes.

    Args:
        rows: Evidence rows held for the parent strategy.
        today: Reference date the decay verdict is taken against.

    Returns:
        A tuple of refusal reason strings; empty when adaptation may proceed.
    """
    if not rows:
        return ("insufficient-evidence: parent has no evidence rows",)

    has_usable = False
    saw_stale = False
    saw_weak = False
    for row in rows:
        decay = classify_decay(row.date_ranges, today)
        if row.evidence_quality == QUALITY_ADEQUATE and decay != DECAY_STALE:
            has_usable = True
        if decay == DECAY_STALE:
            saw_stale = True
        if row.evidence_quality != QUALITY_ADEQUATE:
            saw_weak = True

    if has_usable:
        return ()

    reasons: list[str] = []
    if saw_stale:
        reasons.append(
            "stale-evidence: parent has no fresh or aging adequate evidence"
        )
    if saw_weak or not saw_stale:
        reasons.append("insufficient-evidence: parent has no adequate evidence")
    return tuple(reasons)
