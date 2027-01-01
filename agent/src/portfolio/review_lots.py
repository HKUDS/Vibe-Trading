"""A separate long-only candidate book. Only arithmetic is shared with Paper."""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from pydantic import Field, AwareDatetime
from .review_scenarios import stress_change
from .review_market import Evidence, Text, Currency, Price, Fraction, identity
from .review_research import Selection, linked


class Candidate(Evidence):
    id: Text | None = Field(None, exclude=True, description="Optional identity check from a previous review. Must match symbol and currency.")
    symbol: Text
    currency: Currency
    pin: Selection | None = Field(None, description="Exact structured research revision supporting this symbol. For a quote-based candidate save a theme/v1 stock-pool result, then use only {idea,revision}. Ordinary notes and watch previews are not saved stock pools. Omit binding for research-only evidence.")
    source: str = ""
    price: Price | None = None
    at: AwareDatetime | None = None
    lot: int | None = Field(None, ge=1, strict=True)
    account: Text = Field(description="Snapshot alias, e.g. account_1. Do not use the Paper UUID here.")
    settled_usd: float | None = Field(None, ge=0, strict=True)
    eligible: bool | None = Field(None, strict=True)
    minimum_fee_usd: float = Field(ge=0, strict=True)
    max_age_hours: int = Field(default=24, ge=1, le=168)
    cap: Fraction = 1


def validate(candidates, snapshot, book):
    from .fx import to_usd
    from src.paper.prices import normalize

    at = datetime.fromisoformat(snapshot["created_at"])
    accounts = {f"account_{i}": a for i, a in enumerate(snapshot["accounts"], 1)}
    held = {r["id"] for r in book["rows"]}
    rates = {k: Decimal(str(v)) for k, v in snapshot["fx"]["rates"].items() if v}
    result = []
    seen = set()
    for c in candidates:
        key = identity(c.symbol, c.currency)
        if c.id is not None and c.id != key:
            raise ValueError("candidate.id must match the canonical listing for its symbol and currency")
        a = accounts.get(c.account)
        if not a:
            raise ValueError("candidate.account must reference a captured account alias "
                             f"({', '.join(accounts)}), not a broker or paper_account ID")
        if not key or key in held or (key, c.account) in seen:
            raise ValueError("select a new qualified listing and a captured account once")
        seen.add((key, c.account))
        symbol, market = normalize(c.symbol)
        gaps = []
        if symbol != c.symbol or c.currency not in rates:
            gaps.append("currency")
        if (
            c.price is None
            or not c.source.strip()
            or not c.at
            or not 0 <= (at - c.at).total_seconds() <= 3600 * c.max_age_hours
        ):
            gaps.append("quote")
        if c.lot is None:
            gaps.append("lot")
        if c.eligible is not True:
            gaps.append("ineligible")
        if c.settled_usd is None or c.settled_usd > float(a.get("cash_usd") or 0):
            gaps.append("settled_cash")
        project = None
        if c.pin and c.pin.revision:
            try:
                data = linked(c.pin, snapshot, book)
            except ValueError as exc:
                if str(exc) == "decision_not_found" and c.pin.day and not (c.pin.binding or c.pin.version):
                    raise ValueError("decision_not_found: a research stock-pool candidate pin uses only idea and revision. "
                                     "Remove day for that source; day selects a dated Paper decision and requires its actual binding/version.") from exc
                raise
            project = data["project"]
            r = data["rows"][0]
            if not r.get("visible") or not (
                r.get("symbol") == symbol
                or symbol in (r.get("members") or [])
                or (r.get("proposals") or {}).get(symbol) is not None
                or any(t["symbol"] == symbol for t in data["targets"])
            ):
                gaps.append("revision")
        elif snapshot["snapshot_id"] != "sample":
            gaps.append("revision")
        usd = None if gaps else float(to_usd(Decimal(str(c.price)), c.currency, rates))
        result.append(dict(**c.model_dump(mode="json"), id=key, market=market, gaps=gaps, unit_usd=usd,
                           project=project))
    return result


def round_book(rows, plan, snapshot, allocation, accounts=None):
    """Allocate in declared account order using settled cash and no transfer or sale credit."""
    from src.paper.rebalance import _round

    nav = float(snapshot["totals"]["usd"])
    base = {r["id"]: r["current"] for r in allocation["rows"]}
    target = {r["id"]: r["target"] for r in allocation["rows"]}
    weights = dict(base)
    cash = {}
    lines = []
    fees = traded = 0
    violations = []
    for r in rows:
        k = r["id"]
        acct = r["account"]
        if r["gaps"]:
            continue
        desired = max(0, target[k] - weights[k]) * nav
        unit = r["unit_usd"]
        lot = r["lot"]
        allowance = r["settled_usd"]
        if cash.setdefault(acct, allowance) > allowance or any(
            x["account"] == acct and x["settled_usd"] != allowance for x in rows if not x["gaps"]
        ):
            raise ValueError("one settled balance per account")
        free = min(cash[acct], max(0, (weights["CASH"] - plan.min_cash) * nav))
        floor = r["minimum_fee_usd"]
        available = max(0, min(desired, free - floor, free / (1 + plan.fee_bps / 10000)))
        item = SimpleNamespace(symbol=r["symbol"], market=r["market"])
        qty = _round(item, Decimal(str(available)) / Decimal(str(unit)), {item.symbol: lot}, multiple=lot)
        amount = qty * unit
        fee = max(floor, amount * plan.fee_bps / 10000) if qty else 0
        cash[acct] -= amount + fee
        fees += fee
        traded += amount
        weights[k] += amount / nav
        weights["CASH"] -= (amount + fee) / nav
        lines.append(
            dict(
                id=k,
                account=acct,
                ideal=desired / unit,
                quantity=qty,
                amount_usd=amount,
                fee=fee,
                shortfall=desired - amount,
                remaining=cash[acct],
                weight=amount / nav,
            )
        )
    for k, v in target.items():
        if k != "CASH" and abs(weights[k] - v) > 1e-9:
            violations.append(k + " target_gap")
    if traded / nav > plan.turnover_limit + 1e-9:
        violations.append("turnover_limit")
    if plan.new_cash is not None and traded + fees > plan.new_cash * nav / allocation["nav"] + 1e-9:
        violations.append("new_cash")
    if any(v > plan.max_weight for k, v in weights.items() if k != "CASH"):
        violations.append("max_weight")
    net = 1 - fees / nav
    if net <= 0:
        raise ValueError("fees exceed portfolio")
    net_weights = {k: v / net for k, v in weights.items()}
    display = allocation["nav"]
    stress = sum(weights[k] * shock * display for k, shock in plan.shocks.items()) if plan.shocks else None
    allocation["plans"].append(
        dict(
            plan="rounded",
            weight_basis="net",
            weights=net_weights,
            fees=fees * display / nav,
            traded=traded * display / nav,
            turnover=traded / nav,
            buys=traded * display / nav,
            sells=0,
            **stress_change(allocation.get("before"), stress),
            deviation=sum(abs(net_weights[k] - v) for k, v in target.items()) / 2,
            violations=violations,
            feasible=not violations,
        )
    )
    return dict(rows=lines, settled=cash, fees_usd=fees, weights=net_weights)


class Node(Evidence):
    id: Text
    parent: str = Field("", description="Parent node id, or empty for a root. Child shares must sum to one within each parent.")
    share: Fraction
    listing: str = Field("", description="A leaf must name a canonical ID such as US:AAPL or CASH. Empty means a branch with child nodes.")
    accounts: list[Text] = Field(default_factory=list, max_length=50,
        description="Captured account aliases such as account_1, not Paper UUIDs or broker IDs. Empty inherits permitted parent accounts.")


def hierarchy(nodes, snapshot, book, candidates, blended):
    """Consume the budget once per leaf. Restrictions accumulate from the root."""
    from collections import defaultdict

    children = defaultdict(list)
    for n in nodes:
        children[n.parent].append(n)
    accounts = {f"account_{i}" for i in range(1, len(snapshot["accounts"]) + 1)}
    outputs = []
    targets = {}
    visited = set()
    held = {row["id"] for row in book["rows"]}
    allowed = {}

    def visit(parent, size, permitted, path):
        if abs(sum(n.share for n in children[parent]) - 1) > 1e-9:
            raise ValueError("siblings must use one parent budget: " + parent)
        for node in children[parent]:
            if node.id in visited or not set(node.accounts) <= accounts:
                raise ValueError("invalid node or account: use unique node IDs and captured aliases "
                                 + ", ".join(sorted(accounts)) + "; not Paper UUIDs")
            visited.add(node.id)
            eligible = permitted.intersection(node.accounts) if node.accounts else permitted
            if not eligible:
                raise ValueError("no eligible account for " + node.id)
            key = node.listing
            amount = size * node.share
            outputs.append(dict(**node.model_dump(), weight=amount, path=[*path, node.id], allowed=sorted(eligible)))
            if not key:
                if not children[node.id]:
                    raise ValueError("leaf needs listing=canonical ID or CASH; empty listing marks a branch: " + node.id)
                visit(node.id, amount, eligible, [*path, node.id])
            else:
                if key in targets or children[node.id]:
                    raise ValueError("assign each listing to one leaf only")
                allowed[key] = eligible
                targets[key] = amount

    visit("", 1.0, accounts, [])
    if len(visited) != len(nodes):
        raise ValueError("orphaned or cyclic allocation")
    if blended and any(abs(targets.get(k, 0) - blended.get(k, 0)) > 1e-9 for k in set(targets) | set(blended)):
        raise ValueError("tree and sleeve targets differ")
    for row in candidates:
        if row["account"] not in allowed.get(row["id"], accounts):
            row["gaps"].append("account_restricted")
    issues = []
    for i, position in enumerate(snapshot["positions"]):
        key = book["rows"][i]["id"]
        if key in allowed and allowed[key] != accounts:
            account = [
                f"account_{j}"
                for j, a in enumerate(snapshot["accounts"], 1)
                if a["source_id"] == position.get("source_id")
            ]
            if (
                len(account) != 1
                or account[0] not in allowed[key]
                or targets[key] > sum(v["weight"] for v in book["rows"] if v["id"] == key) + 1e-9
            ):
                issues.append(key + " account_restricted")
    for k in targets:
        if k != "CASH" and k not in held and not any(v["id"] == k and not v["gaps"] for v in candidates):
            issues.append(k + " missing_account")
    return dict(rows=outputs, targets=targets, issues=issues)


def deficits(tree, weights):
    for n in tree["rows"]:
        leaves = [r["listing"] for r in tree["rows"] if n["id"] in r["path"] and r["listing"]]
        n["current"] = sum(weights.get(k, 0.0) for k in leaves)
        n["shortfall"] = max(0, n["weight"] - n["current"])
