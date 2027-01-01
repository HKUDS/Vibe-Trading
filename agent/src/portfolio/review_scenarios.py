"""Hypothetical allocations and contract delivery without an execution adapter."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, Field

from .review_market import Currency, Evidence, Fraction, Money, Price, Text, identity


from .review_active import Risk


class Plan(Evidence):
    active_risk: Risk | None = None
    find_alternative: bool = False
    exposure_caps: dict[Text, Fraction] = Field(default_factory=dict, max_length=60)
    targets: dict[Text, Fraction] = Field(description="All target weights, including CASH, must sum to 1. Use the selected book canonical IDs such as US:AAPL.")
    shocks: dict[Text, Money] = Field(default_factory=dict)
    turnover_limit: float = Field(strict=True, ge=0, le=2, description="Maximum gross buys plus sells divided by captured NAV. Keep this separate from the cash spending budget.")
    fee_bps: float = Field(strict=True, ge=0, le=10000)
    max_weight: Fraction = 1
    min_cash: Fraction = 0
    new_cash: Money | None = Field(None, ge=0, description="Maximum USD amount of already captured cash that may be spent on buys plus fees. It is not an external deposit and does not replace turnover_limit. Use with no_sell for cash-only deployment.")
    no_sell: bool = Field(False, strict=True)
    band: Fraction | None = Field(default=None, description="Absolute portfolio-weight deviation band. Two percentage points is 0.02. Equality does not trigger a trade. Remaining outside-band deviation is reported.")


def stress_change(before, after):
    """Compare signed P/L without rounding individual positions.

    Args:
        before: Covered original P/L in display currency, or None.
        after: Covered plan P/L on the same shocks, or None.

    Returns:
        Signed improvement, with a loss comparison only for a loss baseline
        and a nonpositive result. Preserve raw values for later aggregation.
    """
    delta = None if before is None or after is None else after - before
    reduction = delta if delta is not None and before < 0 and after <= 0 else None
    return dict(stress=after, delta=delta, loss_reduction=reduction,
                loss_reduction_ratio=reduction / abs(before) if reduction is not None else None)


def scenarios(proposal, plan, supported):
    """Compare proportional progress along a single pre-fee target path.

    Args:
        proposal: Result of the pinned portfolio rebalance validator.
        plan: Explicit assumptions and constraints.
        supported: Listings eligible for linear spot shocks.

    Returns:
        Three plans and line-level stress changes, all in display currency.
    """
    base = proposal["rows"]
    total = sum(r["current_value"] for r in base)
    if plan.shocks.keys() - {r["canonical_id"] for r in base} or "CASH" in plan.shocks:
        raise ValueError("unknown_shock")
    if any(not -1 <= shock <= 100 for shock in plan.shocks.values()):
        raise ValueError("invalid_shock")
    turnover = sum(abs(r["drift"]) for r in base if r["canonical_id"] != "CASH")
    progress = min(1, plan.turnover_limit / turnover) if turnover else 1
    current = {r["canonical_id"]: r["current_weight"] for r in base}
    changes = {r["canonical_id"]: r["change_value"] for r in base if r["canonical_id"] != "CASH"}
    candidates = {
        name: {k: v * scale for k, v in changes.items()}
        for name, scale in (("hold", 0), ("target", 1), ("limited", progress))
    }
    if plan.new_cash is not None or plan.no_sell:
        cash = current["CASH"] * total
        if plan.new_cash is not None and plan.new_cash > cash + 1e-8:
            raise ValueError("new_cash_exceeds_captured_cash")
        budget = min(cash if plan.new_cash is None else plan.new_cash, max(0, cash - plan.min_cash * total)) / (
            1 + plan.fee_bps / 10000
        )
        demand = sum(max(v, 0) for v in changes.values())
        scale = min(1, budget / demand) if demand else 0
        candidates["cash_only"] = {k: max(v, 0) * scale for k, v in changes.items()}
    if plan.band is not None:
        # Equality is inside the no-trade band. A breach triggers the full target.
        breach = any(abs(v) / total > plan.band + 1e-12 for v in changes.values())
        candidates["band"] = candidates["target" if breach else "hold"]
    plans = []
    for label, deltas in candidates.items():
        weights = {k: current[k] + v / total for k, v in deltas.items()}
        weights["CASH"] = current["CASH"] - sum(deltas.values()) / total
        deviation = sum(abs(weights[r["canonical_id"]] - r["target_weight"]) for r in base) / 2
        buys = sum(max(0, x) for x in deltas.values())
        sells = sum(max(0, -x) for x in deltas.values())
        traded = buys + sells
        fees = traded * plan.fee_bps / 10000
        violations = [key for key, w in weights.items() if key != "CASH" and w > plan.max_weight + 1e-10]
        if (plan.no_sell or plan.new_cash is not None) and sells > 1e-8:
            violations.append("no_sell")
        if plan.new_cash is not None and buys + fees > plan.new_cash + 1e-8:
            violations.append("new_cash")
        if plan.band is not None and any(abs(changes[k] - v) / total > plan.band + 1e-12 for k, v in deltas.items()):
            violations.append("outside_band")
        if traded / total > plan.turnover_limit + 1e-10:
            violations.append("turnover_limit")
        if weights["CASH"] - fees / total < plan.min_cash - 1e-10:
            violations.append("min_cash")
        plans.append(
            dict(
                plan=label,
                weights=weights,
                deviation=deviation,
                turnover=traded / total,
                buys=buys,
                sells=sells,
                changes=deltas,
                traded=traded,
                fees=fees,
                weight_basis="gross",
                violations=violations,
            )
        )
    rows = []
    for r in base:
        key = r["canonical_id"]
        shock = 0 if key == "CASH" else plan.shocks.get(key) if key in supported else None
        before = r["current_value"] * shock if shock is not None else None
        after = r["target_value"] * shock if shock is not None else None
        rows.append(
            dict(
                id=key,
                current=r["current_weight"],
                target=r["target_weight"],
                shock=shock,
                before=before,
                after=after,
                delta=after - before if shock is not None else None,
            )
        )
    active = any(r["shock"] is not None and r["id"] != "CASH" for r in rows)
    sums = {
        key: sum(r[key] for r in rows if r[key] is not None) if active else None for key in ("before", "after", "delta")
    }
    for scenario in plans:
        impacts = {
            r["id"]: scenario["weights"][r["id"]] * total * r["shock"] if r["shock"] is not None else None for r in rows
        }
        stressed = sum(v for v in impacts.values() if v is not None) if active else None
        scenario.update(
            **stress_change(sums["before"], stressed),
            impacts=impacts,
            feasible=not scenario["violations"],
        )
    return dict(
        benchmark_plan="target",
        currency=proposal["currency"],
        nav=total,
        fx_as_of=proposal["fx_as_of"],
        plans=plans,
        rows=rows,
        uncovered=[r["id"] for r in rows if r["shock"] is None],
        **sums,
    )


class Settlement(Evidence):
    contract: Text = Field(description="Contract identifier from the chain, separate from the underlying.")
    symbol: Text = Field(description="Exchange-qualified underlying, e.g. AAPL.US for USD (not AAPL or US:AAPL).")
    currency: Currency
    expiry: date
    source: Text | None = None
    verified_at: AwareDatetime | None = Field(None, description=(
        "Time the contract terms were checked, with zone, no later than the portfolio valuation. "
        "Use the actual chain retrieval time if verified there. Quote and trade times are separate. "
        "Absent verification leaves this contract uncovered."
    ))
    delivery: Literal["physical", "cash", "unknown"]
    kind: Literal["call", "put"]
    contracts: int = Field(strict=True, ge=-100000, le=100000)
    multiplier: int | None = Field(None, strict=True, gt=0, le=100000)
    strike: Price
    spot: Price
    shares: Money
    cash: Money
    stock_margin: Fraction | None = None


def settlement(case):
    """Model one terminal scenario with signed units and exclusive delivery legs."""
    from src.quantlib.option_margin import Exposure, PortfolioMargin, stress_margin

    if not case.contracts or not identity(case.symbol, case.currency):
        raise ValueError("contract_identity: use exchange-qualified underlying symbol (e.g. AAPL.US), "
                         "its currency, and nonzero signed contracts. Keep the chain identifier in contract.")
    info = case.model_dump(mode="json")
    if (
        not case.multiplier
        or not case.source
        or not case.verified_at
        or case.verified_at.date() > case.expiry
        or case.delivery == "unknown"
    ):
        return dict(**info, reason="unverified_contract")
    units = case.contracts * case.multiplier
    leg = Exposure(case.symbol, case.kind, case.strike, 0, case.spot, 0, units)
    intrinsic, requirement = stress_margin([leg], PortfolioMargin())
    delivered = 0
    cash = 0
    if intrinsic:
        if case.delivery == "cash":
            cash = intrinsic
        else:
            delivered = units if case.kind == "call" else -units
            cash = -delivered * case.strike
    after = case.shares + delivered
    margin_before = margin_after = None
    if case.stock_margin is not None:
        margin_before = abs(case.shares) * case.spot * case.stock_margin + requirement
        margin_after = abs(after) * case.spot * case.stock_margin
    gaps = []
    if case.cash + cash < 0:
        gaps.append("cash_shortfall")
    if after < 0:
        gaps.append("short_stock")
    return dict(
        **info,
        outcome=case.delivery if intrinsic else "worthless",
        cash_after=case.cash + cash,
        shares_after=after,
        cash_delta=cash,
        shares_delta=delivered,
        margin_before=margin_before,
        margin_after=margin_after,
        option_margin=requirement,
        margin_delta=None if margin_before is None else margin_after - margin_before,
        gaps=gaps,
    )
