"""One gross-margin path, two existing engines, no inferred financial inputs."""

from dataclasses import asdict
from datetime import datetime
import math

from src.quantlib.valuation.artifact import build_dcf_artifact, diff_artifacts
from src.quantlib.valuation.contracts import Assumption
from src.quantlib.valuation.dcf import run_dcf
from src.quantlib.valuation.threestatement import project_three_statement

_OPTIONS = dict(
    capital_structure_basis="target", discounting_convention="mid_year", terminal_value_method="perpetuity_growth"
)


def _artifact(case, opening, margins):
    drivers = {**case.drivers, case.driver: margins}
    if len(set(drivers["tax_rate"])) != 1:
        raise ValueError("DCF requires a constant tax rate")
    periods = project_three_statement(opening, drivers).periods
    if not all(p.converged for p in periods):
        raise ValueError("three-statement projection did not converge")
    flows = [p.cash_flow_statement for p in periods]
    inputs = dict(
        case.dcf,
        ebit=[p.income_statement.ebit for p in periods],
        depreciation_amortization=[f.depreciation_amortization for f in flows],
        capex=[f.capex for f in flows],
        delta_nwc=[f.change_in_net_working_capital for f in flows],
        total_debt=opening["revolver_balance"],
        cash_and_equivalents=opening["cash"],
        tax_rate=drivers["tax_rate"][0],
    )
    for key in ("terminal_growth", "exit_multiple"):
        inputs[key] = Assumption(name=key, value=inputs[key], basis=case.baseline_basis)
    result = run_dcf(inputs, **_OPTIONS)
    return build_dcf_artifact(inputs=inputs, result=result, generated_at=datetime.fromisoformat(case.as_of), **_OPTIONS)


def _impact(old, new, shares):
    diff = diff_artifacts(old, new)
    a, b = old.result, new.result
    explicit = (b.pv_of_explicit_fcff - a.pv_of_explicit_fcff) / shares
    terminal = (b.pv_of_terminal_value - a.pv_of_terminal_value) / shares
    change = b.value_per_share - a.value_per_share
    # Net debt can change on restatement. Keep the equity bridge distinct.
    equity = change - explicit - terminal
    return dict(
        delta=change,
        baseline_per_share=a.value_per_share,
        change_ratio=change / a.value_per_share if a.value_per_share > 0 else None,
        explicit=explicit,
        terminal=terminal,
        equity=0 if math.isclose(equity, 0, abs_tol=1e-10) else equity,
        inputs=[asdict(row) for row in diff.changed_inputs],
        outputs=[
            asdict(row)
            for row in diff.changed_outputs
            if row.path.endswith((".value_per_share", ".pv_of_explicit_fcff", ".pv_of_terminal_value"))
        ],
    )


def calculate(case, opening=None, *, previous=None):
    """Price only supported, explicitly sized scenarios.

    Args:
        case: Validated case.
        opening: Restated opening snapshot, if any.
        previous: Pair of prior case and opening for a fixed-date comparison.

    Returns:
        Per-share bridge, or an explicit calculation gap.
    """
    rows = []
    result = dict(scenarios=rows, gaps=[], model="gross-margin/v1")
    if not case.scenarios or not case.basis or not case.baseline_basis:
        result["gaps"].append("missing magnitude or basis")
        return result
    try:
        shares = case.dcf["diluted_shares"]
        for path in case.scenarios:
            artifact = _artifact(case, case.opening if opening is None else opening, path.values)
            if not rows:
                base = artifact
                result.update(version=base.model_version, wacc=base.result.wacc_build.wacc)
            r = artifact.result
            rows.append(
                dict(
                    id=path.id,
                    values=path.values,
                    input_hash=artifact.input_hash,
                    ebit=[f.ebit for f in r.fcff_bridge],
                    fcff=[f.fcff for f in r.fcff_bridge],
                    per_share=r.value_per_share,
                    **_impact(base, artifact, shares),
                )
            )
        if case.inverse:
            result["inverse"] = reverse(case, case.opening if opening is None else opening)
        if previous:
            old, prior = previous
            before = _artifact(old, prior, old.scenarios[0].values)
            result["impact"] = _impact(before, base, shares)
    except (ArithmeticError, KeyError, ValueError, IndexError) as exc:
        result["gaps"].append(str(exc))
    return result


def reverse(case, opening):
    """Solve for a flat annual path and reprice each bracketed root."""
    from scipy.optimize import brentq

    p = case.inverse
    if case.currency != p.currency or case.scale != p.scale or p.diluted_shares != case.dcf["diluted_shares"]:
        return dict(status="unit_mismatch")
    if not p.low < p.high or not (
        -1 < p.low and p.high <= 10 if case.driver == "revenue_growth" else 0 <= p.low and p.high <= 1
    ):
        return dict(status="invalid_interval")

    def objective(x):
        return _artifact(case, opening, [x] * len(case.periods)).result.value_per_share - p.price

    roots = []
    gaps = []
    prior=0.
    left = None
    for i in range(65):
        x = p.low + (p.high - p.low) * i / 64
        try:
            y = objective(x)
            root = x if abs(y) < 1e-8 else brentq(objective, left, x) if left is not None and prior * y < 0 else None
            if root is not None and (not roots or abs(roots[-1]["value"] - root) > 1e-7):
                error = objective(root)
                if abs(error) < 1e-6:
                    roots.append(dict(value=root, price=p.price + error, error=error))
                else:
                    gaps.append(x)
            left = x
            prior = y
        except (ValueError, ArithmeticError):
            gaps.append(x)
            left = None
    return dict(
        driver=case.driver,
        rows=roots,
        gaps=gaps,
        status="incomplete" if gaps else "multiple" if len(roots) > 1 else "solved" if roots else "no_bracket",
    )
