"""Shared Alpha Zoo panel preparation, evaluation and evidence metadata."""

from __future__ import annotations

import logging
from typing import Any

from src.factors.data_availability import build_availability_contract
from src.factors.registry import RegistryError, SkipAlpha
from src.factors.research_contract import build_bench_research_contract
from src.factors.universes.registry import validate_data_requirements

logger = logging.getLogger(__name__)


def prepare_panel(reg, alpha_ids, universe, period, horizon, *, load, enrich, parse_period, returns, on_stage=None):
    """Load supported inputs once and create aligned forward returns.

    Args:
        reg: Selected registry.
        alpha_ids: Eligible factors.
        universe: Panel universe key.
        period: Evaluation dates.
        horizon: Forward bars.
        load: Universe loader.
        enrich: Point-in-time enrichment function.
        parse_period: Date range resolver.
        returns: Forward return builder.
        on_stage: Optional UI stage callback.

    Returns:
        Enriched panel and forward returns.

    Raises:
        ValueError: The data requirements or requested inputs cannot be met.
    """
    try:
        validate_data_requirements(reg, alpha_ids, universe)
        if on_stage:
            on_stage("loading_data")
        panel = load(universe, period)
    except (ValueError, NotImplementedError, RuntimeError) as exc:
        raise ValueError(f"universe load failed: {exc}") from exc
    try:
        panel = enrich(reg, alpha_ids, panel, universe, *parse_period(period))
        if on_stage:
            on_stage("preparing_returns")
        return panel, returns(panel, horizon=horizon)
    except Exception as exc:
        raise ValueError(f"forward returns failed: {exc}") from exc


def score_one(score, aid):
    """Isolate a single factor failure.

    Args:
        score: Evaluation function.
        aid: Factor identifier.

    Returns:
        A row or a typed skip record.
    """
    try:
        return {"row": score(aid)}
    except (SkipAlpha, RegistryError, RuntimeError, KeyError, ValueError) as exc:
        return {"skip": {"id": aid, "reason": str(exc), "kind": "typed"}}
    except Exception as exc:
        logger.exception("Unexpected bench failure on %s", aid)
        return {"skip": {"id": aid, "reason": f"unexpected: {exc}", "kind": "unexpected"}}


def collect_rows(results, total, on_progress):
    """Collect serial scores or completed worker responses.

    Args:
        results: Pairs of factor id and score_one result.
        total: Number of eligible factors.
        on_progress: Optional completion callback.

    Returns:
        Successful rows and skipped factors.
    """
    rows, skipped = [], []
    for count, (aid, result) in enumerate(results, 1):
        if "row" in result:
            rows.append(result["row"])
        else:
            skipped.append(result["skip"])
        if on_progress is not None:
            try:
                on_progress(count, total, aid)
            except Exception:
                logger.exception("on_progress callback raised; ignoring")
    return rows, skipped


def evaluate_series(alpha_ids, score, on_progress=None):
    """Run the selected scorer in order.

    Args:
        alpha_ids: Eligible factor ids.
        score: Standard or strict scorer.
        on_progress: Optional completion callback.

    Returns:
        Successful rows and skipped factors.
    """
    return collect_rows(((aid, score_one(score, aid)) for aid in alpha_ids), len(alpha_ids), on_progress)


def evidence_metadata(reg, alpha_ids, panel, universe, period, **research):
    """Attach availability and research lineage to the panel metadata.

    Args:
        reg: Selected registry.
        alpha_ids: Eligible factors.
        panel: Enriched panel.
        universe: Universe key.
        period: Evaluation dates.
        **research: Mode, horizon and optional transformation history.

    Returns:
        Evidence metadata for API, CLI and HTML reports.
    """
    universe_meta_raw = panel.get("_meta") if isinstance(panel, dict) else None
    universe_meta: dict[str, Any] = {}
    if universe_meta_raw is not None:
        try:
            # Could be a pandas object or a plain dict.
            if hasattr(universe_meta_raw, "to_dict"):
                universe_meta = dict(universe_meta_raw.to_dict())
            else:
                universe_meta = dict(universe_meta_raw)
        except Exception:  # noqa: BLE001
            universe_meta = {"raw": str(universe_meta_raw)}

    required_fields = sorted(
        {
            str(column)
            for aid in alpha_ids
            for column in (reg.get(aid).meta or {}).get("columns_required", [])
        }
    )
    universe_meta["data_availability"] = build_availability_contract(
        panel,
        universe=universe,
        period=period,
        required_fields=required_fields,
    )
    universe_meta["research"] = build_bench_research_contract(
        universe=universe, period=period, factor_ids=alpha_ids, **research,
    )
    return universe_meta


def attach_cost_replay(entry, metadata, reg, ranked, panel, universe, costs):
    """Attach the optional execution diagnostic or mark the bench as failed.

    Args:
        entry: Benchmark result to mark on a replay failure.
        metadata: Benchmark metadata receiving the replay.
        reg: Factor registry used by the benchmark.
        ranked: Rows ordered by information ratio.
        panel: Benchmark market data.
        universe: Benchmark universe key.
        costs: Explicit cost assumptions, or None to omit the diagnostic.

    Returns:
        Whether the benchmark can publish its successful results.
    """
    if costs is None:
        return True
    from src.factors.cost_replay import CostScenario, replay_leader

    try:
        metadata["cost_replay"] = replay_leader(
            reg, ranked, panel, universe, CostScenario.model_validate(costs)
        )
    except (KeyError, RuntimeError, ValueError) as exc:
        entry.update(status="error", error=f"Cost replay failed: {exc}")
        return False
    return True
