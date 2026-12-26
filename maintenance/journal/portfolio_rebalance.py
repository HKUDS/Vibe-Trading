"""Deterministic, sell-only what-if plans for the fixed synthetic portfolio."""

from fractions import Fraction
from math import ceil

from .portfolio_limits import BUDGETS, SYMBOLS, evaluate
from .replay_thesis_evidence import _read_object
from .strategy_card import encode

METHOD = "paper-reduce.v1"


def _candidate(data):
    """Prefer lots addressing more breaches, then larger notional and stable IDs."""
    excess = {}
    nav = data["nav_cents"]
    for row in data["checks"]:
        if row["state"] != "breach":
            continue
        delta = -Fraction(row["headroom"])
        if row["unit"] == "pct":
            delta *= Fraction(nav, 100)
        excess[row["kind"], row["subject"]] = delta

    sources = data["sources"]
    lots = []
    for strategy in BUDGETS:
        for symbol in SYMBOLS:
            held = sources["allocation"]["value"][strategy][symbol]
            if not held:
                continue
            price = sources[symbol]["value"]
            keys = [
                ("budget", strategy),
                ("weight", strategy),
                ("concentration", symbol),
                ("invested", "core"),
            ]
            reasons = [k for k in keys if k in excess]
            if reasons:
                size = min(held, ceil(max(excess[k] for k in reasons) / price))
                lots.append((-len(reasons), -price * held, strategy, symbol, size, price, reasons))
    if not lots:
        return None
    _, _, strategy, symbol, size, price, reasons = min(lots)
    return dict(
        strategy=strategy,
        symbol=symbol,
        shares=size,
        price_cents=price,
        proceeds_cents=size * price,
        reasons=[dict(kind=k, subject=s) for k, s in reasons],
    )


def _reduce(doc, leg):
    """Update only the private simulation copy. Never refresh evidence timestamps."""
    src = doc["sources"]
    symbol = leg["symbol"]
    src["allocation"]["value"][leg["strategy"]][symbol] -= leg["shares"]
    src["inventory"]["value"][symbol] -= leg["shares"]
    src["cash"]["value"] += leg["proceeds_cents"]


def simulate(raw: bytes, *, as_of: str) -> tuple[dict, bytes | None]:
    """Return risk comparisons and a reproducible projected snapshot, if meaningful."""
    before = evaluate(raw, as_of=as_of)
    base = dict(method=METHOD, before=before, fee_cents=0, slippage_bps=0)

    def blocked(reason):
        return dict(base, state="blocked", reason=reason, legs=[], after=None), None

    if before["unknown"]:
        return blocked("incomplete_evidence")
    if before["passed"]:
        return dict(base, state="unchanged", reason="within_limits", legs=[], after=before), raw
    if any(r["kind"] == "planned" and r["state"] == "breach" for r in before["checks"]):
        return blocked("budget_policy_required")

    doc = _read_object(raw, "portfolio")
    current = before
    legs = []
    # Each iteration clears at least one constraint or exhausts a lot.
    for _ in range(len(BUDGETS) * len(SYMBOLS) + len(before["checks"])):
        leg = _candidate(current)
        if not leg:
            break
        _reduce(doc, leg)
        if doc["sources"]["cash"]["value"] > 10**12:
            return blocked("cash_out_of_range")
        projected = encode(doc) + b"\n"
        current = evaluate(projected, as_of=as_of)
        if current["nav_cents"] != before["nav_cents"] or current["unknown"]:
            return blocked("recheck_failed")
        legs.append(leg)
        if current["passed"]:
            return dict(base, state="proposed", reason="limits_restored", legs=legs, after=current), projected
    return blocked("recheck_failed")
