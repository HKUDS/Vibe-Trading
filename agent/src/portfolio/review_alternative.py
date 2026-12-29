"""Nearest long-only draft with explicit lot and minimum fee terms."""

from collections import defaultdict
from types import SimpleNamespace
from .review_scenarios import stress_change
from .review_budget import check_caps


def alternative(plan, book, allocation, snapshot, candidates, caps):
    """Minimize target error in dollars, with whole lots and the original hard limits."""
    import numpy as np
    from scipy.optimize import milp, Bounds, LinearConstraint
    from src.paper.rebalance import _round
    from decimal import Decimal

    nav = snapshot["totals"]["usd"]
    scale = allocation["nav"] / nav
    start = {r["id"]: r["current"] for r in allocation["rows"]}
    target = {r["id"]: r["target"] for r in allocation["rows"]}
    lines = []
    balances = {}
    for key, w in start.items():
        if key == "CASH" or abs(w - target[key]) < 1e-10 and w <= plan.max_weight + 1e-10:
            continue
        directions = [1] if plan.no_sell or plan.new_cash is not None or not w else ([1, -1] if w < target[key] else [-1, 1])
        choices = [c for c in candidates if c["id"] == key]
        if not choices:
            held = [(p, r) for p, r in zip(snapshot["positions"], book["rows"]) if r["id"] == key]
            if len(held) != 1 or len(snapshot["accounts"]) != 1 or not str(held[0][1]["symbol"]).endswith(".US"):
                return dict(status="missing", reason=key + " account_lot")
            pos, r = held[0]
            choices = [
                dict(
                    symbol=r["symbol"],
                    market="us",
                    lot=1,
                    unit_usd=r["usd"] / float(pos["quantity"]),
                    minimum_fee_usd=0,
                    account="account_1",
                    settled_usd=snapshot["accounts"][0]["cash_usd"],
                )
            ]
        for c in choices:
            lot = _round(
                SimpleNamespace(symbol=c["symbol"], market=c["market"]),
                Decimal(c["lot"]),
                {c["symbol"]: c["lot"]},
                multiple=c["lot"],
            )
            if not lot:
                return dict(status="missing", reason=key + " market_lot")
            acct = c["account"]
            balances[acct] = min(balances.get(acct, nav), c["settled_usd"])
            for direction in directions:
                lines.append(
                    dict(
                        id=key, sign=direction, lot=lot, unit=lot * c["unit_usd"], floor=c["minimum_fee_usd"], account=acct
                    )
                )
    n = len(lines)
    error_names = [k for k in start if k != "CASH"]
    dim = max(1, 3 * n + len(error_names))
    basis = np.eye(dim)
    fees = sum(basis[3 * i + 2] for i in range(n)) if n else np.zeros(dim)
    moved = defaultdict(lambda: np.zeros(dim))
    spent = defaultdict(lambda: np.zeros(dim))
    turnover = np.zeros(dim)
    rows = []

    def limit(v, cap):
        rows.append(LinearConstraint(v, -np.inf, cap))

    for i, c in enumerate(lines):
        q, on, f = basis[3 * i : 3 * i + 3]
        delta = q * c["unit"]
        moved[c["id"]] += delta * c["sign"]
        turnover += delta
        limit(on, 1)
        limit(delta - on * nav, 0)
        limit(on * c["floor"] - f, 0)
        limit(delta * plan.fee_bps / 10000 - f, 0)
        if c["sign"] > 0:
            spent[c["account"]] += delta + f
    for acct, v in spent.items():
        limit(v, balances[acct])
    limit(turnover, nav * plan.turnover_limit)
    if plan.new_cash is not None:
        limit(turnover + fees, plan.new_cash / scale)
    for k, w in start.items():
        if k == "CASH":
            continue
        limit(-moved[k], w * nav)
        limit(moved[k] + fees * plan.max_weight, (plan.max_weight - w) * nav)
    limit(sum(moved.values(), np.zeros(dim)) + fees * (1 - plan.min_cash), (start["CASH"] - plan.min_cash) * nav)
    for j, k in enumerate(error_names):
        w = start[k]
        change = moved[k] + target[k] * fees
        error = basis[3 * n + j]
        constant = (w - target[k]) * nav
        limit(change - error, -constant)
        limit(-change - error, constant)
    if caps and caps.caps:

        def exposures(weights):
            sample = dict(weights=weights, violations=[])
            check_caps(caps, book, dict(plans=[sample]))
            return np.array([r["weight"] + r["unknown"] for r in sample["checks"]])

        current = exposures(start)
        coeff = np.zeros((len(current), dim))
        for k in set(c["id"] for c in lines):
            coeff += np.outer(exposures({**start, k: start[k] + 1}) - current, moved[k])
        for row, exposure, cap in zip(coeff, current, caps.caps.values()):
            limit(row + fees * cap, (cap - exposure) * nav)
    risk = plan.active_risk
    if risk:
        from .review_active import setup

        try:
            names, base, groups, cov, assess = setup(
                risk, start, snapshot["created_at"][:10], cutoff=snapshot["created_at"],
                kinds={r["id"]: r["kind"] for r in book["rows"]},
            )
        except ValueError as exc:
            return dict(status="missing", reason=str(exc))
        initial = (np.array([start.get(k, 0.0) for k in names]) - base) * nav
        changes = np.array([moved[k] for k in names]) + np.outer(base, fees)

        def restrict(axis, bound):
            limit(axis @ changes + bound * fees, bound * nav - axis @ initial)

        for axis in groups:
            restrict(axis, risk.sector_cap)
            restrict(-axis, risk.sector_cap)
        for item in allocation["plans"]:
            item["active_risk"] = assess(item["weights"])
            if not item["active_risk"]["eligible"]:
                item["violations"].append("active_risk")
                item["feasible"] = False
    for _ in range(48):
        result = milp(
            # Cash holds the residual of unmet asset targets. Penalizing it twice
            # would push another asset past its soft target to absorb spare cash.
            # A fictitious fee can improve asset error by at most one dollar.
            basis[3 * n : 3 * n + len(error_names)].sum(axis=0) + fees * 1.001 + turnover * 1e-8,
            integrality=[1, 1, 0] * n + [0] * (dim - 3 * n),
            constraints=rows,
            bounds=Bounds(0, np.inf),
            options={"time_limit": 2.0},
        )
        if not risk or not result.success:
            break
        x = initial + changes @ result.x
        norm = np.sqrt(max(0.0, x @ cov @ x))
        if norm <= risk.tracking_cap * (nav - fees @ result.x) + 1e-8:
            break
        restrict(cov @ x / norm, risk.tracking_cap)
    else:
        return dict(status="solver_failed", reason="tracking precision")
    if not result.success:
        return dict(status="infeasible" if result.status == 2 else "solver_failed", reason=result.message)
    values = dict(start)
    costs = buys = sells = 0.0
    for i, c in enumerate(lines):
        size = round(result.x[3 * i])
        amount = size * c["unit"]
        cost = max(c["floor"], amount * plan.fee_bps / 10000) if size else 0.0
        c.update(quantity=size * c["sign"] * c["lot"], fee=cost)
        if c["sign"] > 0:
            buys += amount
        else:
            sells += amount
        costs += cost
        values[c["id"]] += c["sign"] * amount / nav
        values["CASH"] -= (c["sign"] * amount + cost) / nav
    if costs >= nav:
        return dict(status="infeasible", reason="fees")
    w = {k: v / (1 - costs / nav) for k, v in values.items()}
    violations = [k for k, v in w.items() if k != "CASH" and v > plan.max_weight + 1e-9]
    if w["CASH"] < plan.min_cash - 1e-9:
        violations.append("min_cash")
    if buys + sells > plan.turnover_limit * nav + 1e-6:
        violations.append("turnover_limit")
    stress = sum(values[k] * v * allocation["nav"] for k, v in plan.shocks.items()) if plan.shocks else None
    draft = dict(
        plan="alternative",
        weight_basis="net",
        weights=w,
        fees=costs * scale,
        buys=buys * scale,
        sells=sells * scale,
        traded=(buys + sells) * scale,
        turnover=(buys + sells) / nav,
        **stress_change(allocation["before"], stress),
        deviation=sum(abs(w[k] - target[k]) for k in target) / 2,
        violations=violations,
        feasible=not violations,
    )
    if risk:
        draft["active_risk"] = assess(w)
        if not draft["active_risk"]["eligible"]:
            violations.append("active_risk")
            draft["feasible"] = False
    if caps:
        check_caps(caps, book, dict(plans=[draft]))
    allocation["plans"].append(draft)
    return dict(
        status="feasible" if draft["feasible"] else "infeasible",
        constraint_basis=dict(max_weight=plan.max_weight, min_cash=plan.min_cash,
                              no_sell=plan.no_sell, new_cash=plan.new_cash,
                              turnover_limit=plan.turnover_limit,
                              exposure_caps=dict(caps.caps) if caps else {},
                              unknown_exposure_policy="full_residual_upper_bound"),
        rows=lines,
        active_risk=draft.get("active_risk"),
        weights=w,
        shortfall={k: target[k] - w[k] for k in w},
        violations=violations,
    )
