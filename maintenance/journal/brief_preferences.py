"""Explain risk preferences independently of the mandatory portfolio rules."""

from collections import defaultdict
from fractions import Fraction

from .portfolio_limits import SYMBOLS


def assess(profile, risk):
    policy = risk["policy"]
    bounds = dict(
        max_symbol_pct=policy["max_symbol_pct"],
        max_strategy_pct=policy["max_strategy_pct"],
        min_cash_pct=100 - policy["max_invested_pct"],
        min_invested_pct=policy["max_invested_pct"],
    )
    groups = defaultdict(list)
    conflicts = []
    active = {}

    def conflict(reason, keys):
        conflicts.append(dict(reason=reason, entries=[p["entry"] for k in keys for p in groups[k]]))

    for record in profile["entries"]:
        groups[record["kind"]].append(record)
    for kind, records in groups.items():
        values = {p["pct"] for p in records}
        if len(values) > 1:
            conflict("different_sources", [kind])
            continue
        value = values.pop()
        violates = value < bounds[kind] if kind == "min_cash_pct" else value > bounds[kind]
        if violates:
            conflict("policy_boundary", [kind])
            continue
        active[kind] = value

    floor = active.get("min_invested_pct", 0)
    for kind, capacity in (
        ("min_cash_pct", 100 - active.get("min_cash_pct", 0)),
        ("max_symbol_pct", len(SYMBOLS) * active.get("max_symbol_pct", 100)),
        ("max_strategy_pct", len(policy["budget_cents"]) * active.get("max_strategy_pct", 100)),
    ):
        if floor > capacity:
            conflict("incompatible_targets", ["min_invested_pct", kind])

    nav = risk["nav_cents"]
    if nav and floor:

        def funded_weight(cap):
            return sum(min(Fraction(cents * 100, nav), cap) for cents in policy["budget_cents"].values())

        if floor > funded_weight(policy["max_strategy_pct"]):
            conflict("budget_capacity", ["min_invested_pct"])
        elif (
            "max_strategy_pct" in active
            and floor > funded_weight(active["max_strategy_pct"])
            and floor <= len(policy["budget_cents"]) * active["max_strategy_pct"]
        ):
            conflict("budget_capacity", ["min_invested_pct", "max_strategy_pct"])

    excluded = {e for problem in conflicts for e in problem["entries"]}
    comparisons = []
    for kind, limit in active.items():
        ids = [r["entry"] for r in groups[kind]]
        if excluded.intersection(ids):
            continue
        target = dict(
            max_symbol_pct="concentration",
            max_strategy_pct="weight",
            min_cash_pct="invested",
            min_invested_pct="invested",
        )[kind]
        for row in risk["checks"]:
            if row["kind"] != target:
                continue
            value = risk["cash_weight_pct"] if kind == "min_cash_pct" else row["observed"]
            state = "unknown"
            if value is not None:
                outside = Fraction(value) > limit if kind.startswith("max") else Fraction(value) < limit
                state = "outside" if outside else "within"
            comparisons.append(
                dict(
                    kind=kind,
                    subject=row["subject"],
                    limit=limit,
                    observed=value,
                    state=state,
                    entries=ids,
                    check=target,
                    refs=row["refs"],
                )
            )
    return dict(conflicts=conflicts, comparisons=comparisons)
