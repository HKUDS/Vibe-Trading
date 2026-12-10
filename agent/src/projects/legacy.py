"""Readers for the stores the project store replaced, used only by the importer.

The old packages are gone; these functions read what they left on disk
(``hypotheses.json`` and ``strategy_store.db`` rows) into the record types the
importer writes. Nothing here writes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchCategory,
    BenchResult,
    DecaySignal,
    DecaySnapshot,
    ModelTier,
    ValidationStatus,
)

_HYPOTHESIS_STATUSES = ("exploring", "testing", "validated", "rejected", "monitoring")


@dataclass(frozen=True)
class LegacyHypothesis:
    """One record of the old ``hypotheses.json`` registry."""

    hypothesis_id: str
    title: str
    thesis: str
    status: str = "exploring"
    universe: str = ""
    signal_definition: str = ""
    data_sources: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    run_cards: list[dict[str, Any]] = field(default_factory=list)
    invalidation_notes: str = ""
    created_at: str = ""


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    return [str(value)]


def read_hypotheses(path: Path) -> list[LegacyHypothesis]:
    """Read every hypothesis the old registry stored, as its own reader did.

    Args:
        path: The registry's JSON file.

    Returns:
        Records in file order; an absent file reads as none.

    Raises:
        ValueError: For a file that is not a JSON list, or an unknown status.
    """
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid hypotheses storage JSON: {path}") from exc
    if not isinstance(raw, list):
        raise ValueError("hypotheses storage must contain a JSON list")
    records = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "exploring")).strip().lower()
        if status not in _HYPOTHESIS_STATUSES:
            raise ValueError(f"unknown hypothesis status {status!r}")
        records.append(LegacyHypothesis(
            hypothesis_id=str(item.get("hypothesis_id", "")),
            title=str(item.get("title", "")),
            thesis=str(item.get("thesis", "")),
            status=status,
            universe=str(item.get("universe", "")),
            signal_definition=str(item.get("signal_definition", "")),
            data_sources=_str_list(item.get("data_sources")),
            skills=_str_list(item.get("skills")),
            run_cards=list(item.get("run_cards") or item.get("backtests") or []),
            invalidation_notes=str(item.get("invalidation_notes", "")),
            created_at=str(item.get("created_at") or ""),
        ))
    return records


def _json_list(value: str | None) -> tuple[Any, ...]:
    if not value:
        return ()
    try:
        loaded = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return ()
    return tuple(loaded) if isinstance(loaded, list) else ()


def artifact_from_row(row: Any) -> Artifact:
    """Read one ``artifacts`` row of the old SDM database.

    Args:
        row: Mapping of column name to value; a missing column reads as None.

    Returns:
        The artifact the old store would have returned.
    """
    return Artifact(
        id=row["id"],
        type=ArtifactType(row["type"]),
        name=row["name"],
        universe=row["universe"],
        source_paper=row["source_paper"],
        source_url=row["source_url"],
        formula_latex=row["formula_latex"],
        theme=_json_list(row["theme"]),
        columns_required=_json_list(row["columns_required"]),
        decay_horizon=row["decay_horizon"],
        signal_definition=row["signal_definition"],
        entry_rules=row["entry_rules"],
        exit_rules=row["exit_rules"],
        position_sizing=row["position_sizing"],
        signal_engine_path=row["signal_engine_path"],
        run_dir=row["run_dir"],
        hypothesis_id=row["hypothesis_id"],
        derived_from=row["derived_from"],
        status=ArtifactStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        disabled_at=row["disabled_at"],
        disabled_reason=row["disabled_reason"],
        developer=row["developer"],
        owner=row["owner"],
        validator=row["validator"],
        approver=row["approver"],
        model_version=row["model_version"],
        artifact_version=row["artifact_version"],
        model_tier=ModelTier(row["model_tier"]) if row["model_tier"] else None,
        intended_use=row["intended_use"],
        limitations=row["limitations"],
        validation_status=(
            ValidationStatus(row["validation_status"]) if row["validation_status"] else ValidationStatus.UNVALIDATED
        ),
        validation_date=row["validation_date"],
    )


def bench_from_row(row: Any) -> BenchResult:
    """Read one ``bench_history`` row of the old SDM database.

    Args:
        row: Mapping of column name to value.

    Returns:
        The bench result.
    """
    category = row["category"]
    return BenchResult(
        id=row["id"],
        artifact_id=row["artifact_id"],
        bench_type=row["bench_type"],
        ic_mean=row["ic_mean"],
        ic_std=row["ic_std"],
        ir=row["ir"],
        ic_positive_ratio=row["ic_positive_ratio"],
        t_stat=row["t_stat"],
        sharpe=row["sharpe"],
        annual_return=row["annual_return"],
        max_drawdown=row["max_drawdown"],
        calmar=row["calmar"],
        category=BenchCategory(category) if category else None,
        train_start=row["train_start"],
        train_end=row["train_end"],
        test_start=row["test_start"],
        test_end=row["test_end"],
        run_dir=row["run_dir"],
        created_at=row["created_at"],
    )


def decay_from_row(row: Any) -> DecaySnapshot:
    """Read one ``decay_snapshots`` row of the old SDM database.

    Args:
        row: Mapping of column name to value.

    Returns:
        The snapshot.
    """
    signal = row["decay_signal"]
    return DecaySnapshot(
        id=row["id"],
        artifact_id=row["artifact_id"],
        rolling_ic_mean=row["rolling_ic_mean"],
        rolling_ir=row["rolling_ir"],
        baseline_ic_mean=row["baseline_ic_mean"],
        ic_ratio=row["ic_ratio"],
        decay_signal=DecaySignal(signal) if signal else None,
        consecutive_warnings=row["consecutive_warnings"],
        detail=row["detail"],
        created_at=row["created_at"],
    )
