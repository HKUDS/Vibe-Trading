"""The decay scan and the single-idea decay check, over strategy and factor ideas.

Ported from the SDM ``sdm_decay_scan`` and ``sdm_status decay_check`` tools
with their thresholds and counting unchanged: the scan covers ideas in
``active`` or ``monitoring``, needs three ``initial``/``periodic`` benches,
reads the snapshot history for the transition and records a snapshot unless
it is a dry run. One rule is new: the scan never moves the lifecycle of an
idea the user wrote. It records the snapshot and reports the transition as
``recommended_transition`` with ``held: user-owned``; the user applies it with
``enable`` / ``disable``.

The check and the scan read the same bench window (``DECAY_BENCH_WINDOW``):
``compute_decay_metrics`` takes its baseline from the oldest five rows of
whichever window it receives, so different limits let the two paths report
different signals for the same stored history (#2526).
"""

from __future__ import annotations

import json
from typing import Any

from .decay import DecayEvaluator
from .decay_metrics import DECAY_BENCH_TYPES, compute_decay_metrics, decay_inputs, has_decay_inputs
from .models import Idea
from .sdm_models import ArtifactStatus, BenchResult, DecaySignal, DecaySnapshot
from .store import ProjectStore, idea_definition_sha256

#: Benches a scan needs before it can judge an idea.
MIN_BENCHES = 3

#: Bench window both the check and the scan read. Keep it in one place: a
#: longer window in one path only shifts the baseline the other path computes
#: (#2526).
DECAY_BENCH_WINDOW = 20


def _decay_benches(store: ProjectStore, idea_id: str) -> list[BenchResult]:
    """Read an idea's decay bench history, newest first, for check and scan."""
    return store.benches(
        idea_id,
        limit=DECAY_BENCH_WINDOW,
        bench_types=DECAY_BENCH_TYPES,
        current_definition=True,
    )


def _prior_signals(store: ProjectStore, idea_id: str) -> list[DecaySignal]:
    history = store.decay_history(idea_id, limit=10, current_definition=True)
    return [snap.decay_signal for snap in reversed(history) if snap.decay_signal is not None]


def check(store: ProjectStore, idea_id: str) -> dict[str, Any]:
    """Recommend a lifecycle change for one idea without applying it.

    Args:
        store: Project store.
        idea_id: Strategy or factor idea.

    Returns:
        ``signal`` (or ``insufficient_data`` with a message), the current
        lifecycle, the recommended transition and the metrics.

    Raises:
        KeyError: For an unknown idea.
        ValueError: For a hypothesis.
    """
    idea = store.get_idea(idea_id)
    if idea is None:
        raise KeyError(f"idea not found: {idea_id}")
    with store._project_lock(idea.project_id):
        return _check_locked(store, idea_id)


def _check_locked(store: ProjectStore, idea_id: str) -> dict[str, Any]:
    idea = store.get_idea(idea_id)
    if idea is None:
        raise KeyError(f"idea not found: {idea_id}")
    if idea.kind == "hypothesis":
        raise ValueError("decay is measured on strategies and factors, not hypotheses")
    benches = _decay_benches(store, idea_id)
    if len(benches) < MIN_BENCHES:
        return {"idea_id": idea_id, "signal": "insufficient_data",
                "message": f"Need at least {MIN_BENCHES} initial or periodic bench results, have {len(benches)}"}
    metrics = compute_decay_metrics(benches)
    if not has_decay_inputs(metrics):
        return {"idea_id": idea_id, "signal": "insufficient_data",
                "message": f"{len(benches)} bench results but no evaluable metric (need ic_mean or sharpe values)"}
    evaluator = DecayEvaluator()
    signal = evaluator.evaluate_decay(**decay_inputs(metrics))
    recommended = evaluator.should_transition(ArtifactStatus(idea.lifecycle), _prior_signals(store, idea_id) + [signal])
    return {
        "idea_id": idea_id,
        "current_lifecycle": idea.lifecycle,
        "signal": signal.value,
        "recommended_transition": recommended.value if recommended else None,
        "metrics": metrics,
    }


def scan(
    store: ProjectStore,
    *,
    universe: str | None = None,
    kind: str | None = None,
    project_id: str | None = None,
    dry_run: bool = False,
    source: str = "agent",
) -> dict[str, Any]:
    """Scan active and monitoring ideas for decay.

    Args:
        store: Project store.
        universe: Only ideas in this universe.
        kind: Only ``strategy`` or ``factor`` ideas.
        project_id: Only ideas in this project.
        dry_run: Report without recording snapshots or moving lifecycles.
        source: Who runs the scan; a user-owned idea moves only for ``user``.

    Returns:
        ``summary`` counts, ``transitions_applied``, ``dry_run`` and one
        entry per scanned idea.

    Raises:
        ValueError: For a kind other than strategy or factor.
    """
    if kind is not None and kind not in ("strategy", "factor"):
        raise ValueError("kind must be strategy or factor")
    targets: list[Idea] = []
    for lifecycle in ("active", "monitoring"):
        targets.extend(
            idea for idea in store.list_ideas(project_id=project_id, lifecycle=lifecycle, universe=universe)
            if idea.kind != "hypothesis" and (kind is None or idea.kind == kind)
        )
    counts = {"total_scanned": 0, "healthy": 0, "warning": 0, "decayed": 0, "critical": 0, "insufficient_data": 0}
    applied = 0
    entries: list[dict[str, Any]] = []
    evaluator = DecayEvaluator()
    # Serialize history, the lifecycle decision and its snapshot with idea edits.
    for target in targets:
        with store._project_lock(target.project_id):
            idea = store.get_idea(target.idea_id)
            if (idea is None or idea.lifecycle != target.lifecycle
                    or (universe and idea.universe != universe)):
                continue
            counts["total_scanned"] += 1
            benches = _decay_benches(store, idea.idea_id)
            metrics = compute_decay_metrics(benches) if len(benches) >= MIN_BENCHES else {}
            if len(benches) < MIN_BENCHES or not has_decay_inputs(metrics):
                counts["insufficient_data"] += 1
                entries.append({"idea_id": idea.idea_id, "title": idea.title, "signal": "insufficient_data",
                                "bench_count": len(benches)})
                continue
            signal = evaluator.evaluate_decay(**decay_inputs(metrics))
            counts[signal.value] = counts.get(signal.value, 0) + 1
            history = _prior_signals(store, idea.idea_id) + [signal]
            recommended = evaluator.should_transition(ArtifactStatus(idea.lifecycle), history)
            consecutive = 0
            for item in reversed(history):
                if item.value == "healthy":
                    break
                consecutive += 1
            entry: dict[str, Any] = {"idea_id": idea.idea_id, "title": idea.title,
                                     "current_lifecycle": idea.lifecycle, "signal": signal.value, "metrics": metrics}
            held = idea.user_owned and source != "user"
            if recommended and not dry_run and not held:
                store.set_lifecycle(idea.idea_id, recommended.value,
                                    reason=f"Decay scan: {signal.value} signal triggered transition", source=source)
                entry["transition"] = {"from": idea.lifecycle, "to": recommended.value}
                applied += 1
            elif recommended:
                entry["recommended_transition"] = recommended.value
                if held and not dry_run:
                    entry["held"] = "user-owned"
            if not dry_run:
                store.record_decay(DecaySnapshot(
                    artifact_id=idea.idea_id,
                    definition_sha256=idea_definition_sha256(idea),
                    rolling_ic_mean=metrics["rolling_ic_mean"],
                    rolling_ir=metrics["rolling_ir"],
                    baseline_ic_mean=metrics["baseline_ic_mean"],
                    ic_ratio=metrics["ic_ratio"],
                    decay_signal=signal,
                    consecutive_warnings=consecutive,
                    detail=json.dumps(metrics, ensure_ascii=False),
                ))
            entries.append(entry)
    return {"summary": counts, "transitions_applied": applied, "dry_run": dry_run, "ideas": entries}
