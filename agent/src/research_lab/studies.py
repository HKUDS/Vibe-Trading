"""Execution-cost experiments and train/select/freeze/test walk-forward runs."""

from __future__ import annotations

from src.research_lab.provenance import evidence_json
from src.utils.file_hash import file_sha256
from src.tools.path_utils import FileRoots

from src.config.accessor import get_env_config

import hashlib
import json
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from backtest.metrics import period_returns
from src.research_lab.execution import constructor_defaults, freeze_run, source_run, trial
from src.research_lab.models import CostRequest, WalkForwardRequest

Progress = Callable[[dict], None]


def cost_sensitivity(request: CostRequest, root: Path, progress: Progress) -> dict:
    """Re-execute the same strategy and price inputs under declared costs.

    Args:
        request: Source run and named execution-cost scenarios.
        root: Destination for the frozen snapshot and trial artifacts.
        progress: Callback receiving scenario progress.

    Returns:
        Measured scenario metrics, ranking, break-even brackets and input provenance.

    Raises:
        ValueError: If source inputs or a trial cannot be validated.
    """
    source = source_run(request.run_dir, roots=FileRoots.from_config(get_env_config().api))
    config, manifest, _, source_hash = freeze_run(source, root, source_card_sha256=request.source_card_sha256)
    input_hash = file_sha256(manifest)
    if not config.get("cash_execution") and (
        request.reporting or any(s.initial_cash is not None for s in request.scenarios)
    ):
        raise ValueError(
            "Capacity scenarios require a daily cash portfolio with volume constraints. "
            "This saved report has no cash_execution policy; keep it unchanged. "
            "Choose an existing native daily cash report, or prepare a separate report "
            "with verified raw daily bars, volume units and the original market's fee and lot rules. "
            "Do not rename the instrument or substitute a different market's minute execution model."
        )
    baseline = {}
    if config.get("cash_execution"):
        card_bytes = (source / "run_card.json").read_bytes()
        if request.source_card_sha256 and hashlib.sha256(card_bytes).hexdigest() != request.source_card_sha256:
            raise ValueError("Source card changed during cost study")
        baseline = {entry["path"]: entry["sha256"] for entry in evidence_json(card_bytes)["artifacts"]}
    other_accounts = []
    if request.reporting:
        from src.research_lab.consolidation import read_accounts, consolidate
        other_accounts = read_accounts(source, request.reporting, roots=FileRoots.from_config(get_env_config().api))
    trial_evidence = {}
    rows = []
    for index, scenario in enumerate(request.scenarios):
        progress(
            {"phase": "cost_sensitivity", "completed": index, "total": len(request.scenarios), "label": scenario.name}
        )
        settings = {
            **config,
            "execution_cost_multiplier": scenario.fee_multiplier,
            "extra_slippage_bps": scenario.extra_slippage_bps,
        }
        if scenario.initial_cash is not None:
            settings["initial_cash"] = scenario.initial_cash
        name = f"cost-{index}"
        measured = trial(root, name, settings, manifest, expected_manifest=input_hash)
        if "evidence" in measured:
            trial_evidence[name] = measured["evidence"]
        row = {**scenario.model_dump(exclude_none=True), **measured["metrics"], "run_dir": measured["run_dir"]}
        if measured.get("execution"):
            from .diagnostics import capacity
            if "evidence" in measured:
                row["capacity"] = capacity(root / "trials" / name, measured["evidence"]["card_sha256"])
            row.update(initial_cash=settings["initial_cash"], execution=measured["execution"])
            if all(settings[k] == config.get(k, default) for k, default in (
                ("initial_cash", None), ("execution_cost_multiplier", 1), ("extra_slippage_bps", 0)
            )):
                files = ["account.csv", "execution.jsonl", "target_positions.csv"]
                if "alpha_portfolio" in config:
                    files.extend(["scores.csv", "factor_weights.csv"])
                changed = [f for f in files if file_sha256(root / "trials" / name / "artifacts" / f)
                           != baseline.get("artifacts/" + f)]
                row["replay"] = {"identical": not changed, "changed": changed, "checked": files}
        if request.reporting:
            row["consolidated"] = consolidate(
                root / "trials" / name, measured["evidence"]["card_sha256"], other_accounts, request.reporting
            )
        if measured.get("benchmark") is not None:
            row["benchmark"] = measured["benchmark"]
        rows.append(row)
    brackets = []
    # These are measured sign-change brackets, never interpolated claims of
    # an exact break-even. Position sizes and fills can change with costs.
    for bps, capital in sorted({(row["extra_slippage_bps"], row.get("initial_cash")) for row in rows}):
        ordered = sorted(
            (row for row in rows if row["extra_slippage_bps"] == bps and row.get("initial_cash") == capital),
            key=lambda row: row["fee_multiplier"],
        )
        for left, right in zip(ordered, ordered[1:]):
            if left["total_return"] * right["total_return"] <= 0 and left["total_return"] != right["total_return"]:
                brackets.append(
                    {
                        "extra_slippage_bps": bps,
                        **({"initial_cash": capital} if capital is not None else {}),
                        "fee_multiplier_interval": [left["fee_multiplier"], right["fee_multiplier"]],
                    }
                )
    return {
        "kind": "cost_sensitivity",
        **({"trial_evidence": trial_evidence} if trial_evidence else {}),
        "rows": rows,
        "break_even_brackets": brackets,
        "break_even_method": "observed_sign_change_only",
        "strategy_sha256": source_hash,
        "input_manifest_sha256": input_hash,
        "cost_scope": "engine execution commissions and transaction taxes; funding and borrow charges unchanged",
        "slippage_scope": (
            "additional adverse basis points added to fixed slippage, followed by linear volume impact"
            if config.get("cash_execution")
            else "additional adverse basis points before the engine's normal slippage and tick rounding"
        ),
        "ranking": [row["name"] for row in sorted(rows, key=lambda row: row["total_return"], reverse=True)],
    }


def fold_boundaries(size, train, test, holdout):
    """Keep the final holdout outside every selection window."""
    limit = size - holdout
    if limit < train + test:
        raise ValueError("snapshot has too few bars for training, testing and the reserved holdout: "
                         f"available evaluation dates={size}; requested {train}+{test}+{holdout}="
                         f"{train+test+holdout}. Keep all three windows inside the evaluation calendar; "
                         "acquisition warm-up does not add evaluated dates. history_audit checks the full "
                         "non-holdout calendar independently of the chosen fold's test length.")
    return limit, list(range(train, limit - test + 1, test))


def walk_forward(request: WalkForwardRequest, root: Path, progress: Progress) -> dict:
    """Select parameters on training data only, then execute frozen OOS folds.

    Every trial uses the ordinary execution engine. Test folds start flat.
    Cash portfolios mark terminal positions, other bar engines liquidate. A reserved
    final holdout is never included in any training or validation fold.

    Args:
        request: Source run, candidates, objective and fold boundaries.
        root: Destination for the sealed plan, snapshot and trial artifacts.
        progress: Callback receiving training and evaluation progress.

    Returns:
        Frozen fold selections, OOS metrics and optional reserved holdout results.

    Raises:
        ValueError: If inputs, trial calendars, scores or sealed artifacts are invalid.
    """
    source = source_run(request.run_dir, roots=FileRoots.from_config(get_env_config().api))
    config, manifest, calendar, code_hash = freeze_run(
        source, root, use_evaluation_calendar=True, source_card_sha256=request.source_card_sha256
    )
    input_hash = file_sha256(manifest)
    if config.get("engine", "daily") != "daily":
        raise ValueError("walk-forward parameter selection currently requires a daily/bar execution engine")
    limit, boundaries = fold_boundaries(len(calendar), request.train_bars, request.test_bars, request.holdout_bars)
    boundaries = boundaries[: request.max_folds]
    sealed = {
        "request": request.model_dump(),
        "strategy_sha256": code_hash,
        "input_manifest_sha256": input_hash,
        "fold_test_starts": [str(calendar[i]) for i in boundaries],
        "holdout_start": str(calendar[limit]) if request.holdout_bars else None,
    }
    seal = hashlib.sha256(json.dumps(sealed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    (root / "sealed_plan.json").write_text(json.dumps({**sealed, "sha256": seal}, indent=2), encoding="utf-8")
    folds = []
    test_returns = []
    count = len(boundaries) * (len(request.candidates) + 1)
    if request.holdout_bars:
        count += len(request.candidates) + 1
    completed = 0
    defaults = constructor_defaults((manifest.parent / "signal_engine.py").read_text(encoding="utf-8"))
    baseline_parameters = {**defaults, **config.get("signal_parameters", {})}
    trial_evidence = {}
    trial_config = dict(config)
    trial_config.pop("warmup_bars", None)

    def evaluate(name: str, phase: str, start: int, stop: int, parameters: dict) -> dict:
        window = calendar[start:stop]
        # Keep the source input start for indicators. Both phases score only
        # their sealed evaluation window.
        settings = {
            **trial_config,
            "end_date": window[-1].isoformat(),
            "evaluation_start_date": window[0].isoformat(),
        }
        measured = trial(root, name, settings, manifest, parameters=parameters, expected_manifest=input_hash)
        if "evidence" in measured:
            trial_evidence[name] = measured["evidence"]
        if not measured["equity"].index.equals(window):
            raise ValueError(f"{phase} trial did not evaluate exactly the sealed calendar window")
        return measured

    def fit_and_test(number: int, boundary: int, end: int, holdout: bool = False):
        nonlocal completed
        start = 0 if request.training == "expanding" else boundary - request.train_bars
        train_results = []
        for index, candidate in enumerate(request.candidates):
            parameters = {**baseline_parameters, **candidate.parameters}
            progress(
                {"phase": "training", "completed": completed, "total": count, "fold": number, "label": candidate.name}
            )
            measured = evaluate(
                f"{'holdout' if holdout else 'fold'}-{number}-train-{index}",
                "training", start, boundary, parameters,
            )
            score = measured["metrics"].get(request.objective)
            if score is None or not np.isfinite(score):
                raise ValueError(f"candidate {candidate.name} has no finite training {request.objective}")
            train_results.append(
                {
                    "name": candidate.name,
                    "parameters": parameters,
                    "score": score,
                    "metrics": measured["metrics"],
                    "run_dir": measured["run_dir"],
                }
            )
            completed += 1
        # Stable input order resolves equal training scores. Test performance
        # does not participate in selection, including the final holdout.
        chosen = max(train_results, key=lambda item: item["score"])
        selection = {
            "parameters": chosen["parameters"],
            "name": chosen["name"],
            "training_start": str(calendar[start]),
            "training_end": str(calendar[boundary - 1]),
            "test_start": str(calendar[boundary]),
            "test_end": str(calendar[end - 1]),
            "plan_sha256": seal,
        }
        selection_path = root / f"selection-{'holdout' if holdout else number}.json"
        selection_path.write_text(json.dumps(selection, sort_keys=True, indent=2), encoding="utf-8")
        selection_hash = file_sha256(selection_path)
        progress(
            {
                "phase": "holdout" if holdout else "testing",
                "completed": completed,
                "total": count,
                "fold": number,
                "label": chosen["name"],
            }
        )
        measured = evaluate(
            f"{'holdout' if holdout else 'fold'}-{number}-test",
            "test", boundary, end, chosen["parameters"],
        )
        if file_sha256(selection_path) != selection_hash or file_sha256(manifest.parent / "signal_engine.py") != code_hash:
            raise ValueError("selected parameters or strategy changed during the frozen test")
        returns = period_returns(measured["equity"]["equity"], float(config.get("initial_cash", 1_000_000)))
        if returns.isna().any() or not np.isfinite(returns).all():
            raise ValueError("OOS equity contains unobserved or non-finite returns")
        completed += 1
        return {
            **selection,
            "fold": number,
            "training": train_results,
            "selection_sha256": selection_hash,
            "test": {"metrics": measured["metrics"], "run_dir": measured["run_dir"]},
        }, returns

    for number, boundary in enumerate(boundaries, 1):
        result, returns = fit_and_test(number, boundary, boundary + request.test_bars)
        folds.append(result)
        test_returns.append(returns)
    holdout_result = None
    if request.holdout_bars:
        holdout_result, holdout_returns = fit_and_test(len(folds) + 1, limit, len(calendar), True)
        holdout_result["total_return"] = float((1 + holdout_returns).prod() - 1)
    diagnostics = {}
    if request.history_audit:
        from .diagnostics import audit
        diagnostics["history_audit"] = audit(root, config, manifest, calendar[:limit], input_hash, trial_evidence, progress)
    combined = pd.concat(test_returns)
    equity = float(config.get("initial_cash", 1_000_000)) * (1 + combined).cumprod()
    pd.DataFrame({"return": combined, "equity": equity}).to_csv(root / "oos_equity.csv")
    return {
        "kind": "walk_forward",
        **diagnostics,
        **({"trial_evidence": trial_evidence} if trial_evidence else {}),
        "mode": "locked" if request.holdout_bars else "strict",
        "plan_sha256": seal,
        "strategy_sha256": code_hash,
        "input_manifest_sha256": input_hash,
        "folds": folds,
        "oos_total_return": float((1 + combined).prod() - 1),
        "oos_bars": len(combined),
        "oos_equity_sha256": file_sha256(root / "oos_equity.csv"),
        "holdout": holdout_result,
        "unused_validation_bars": limit - (boundaries[-1] + request.test_bars),
        "position_policy": ("flat_at_each_fold_marked_at_close_without_liquidation"
                            if "cash_execution" in config else "flat_at_each_fold_with_engine_liquidation_costs"),
        "selection_policy": "training_score_only; input_order_breaks_ties",
        "candidate_count": len(request.candidates),
        "causality": "Parameter isolation is enforced; the strategy's own forecasting logic is not independently certified.",
    }
