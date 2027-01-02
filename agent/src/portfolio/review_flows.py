"""Account-specific deterministic, constant-quote funding paths."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from pydantic import Field, model_validator
from .review_market import Evidence, Text, Money


class Flow(Evidence):
    id: Text
    day: date
    amount_usd: Money
    actual_day: date | None = None
    actual_usd: Money | None = None
    receipt: str = ""


class Schedule(Evidence):
    account: Text
    listing: str = ""
    listings: list[Text] = Field(default_factory=list, max_length=60,
        description="Instead of listing, select multiple canonical equity IDs for one shared account cash plan. Quotes and target weights use the single captured account's NAV, not a second budget per security.")
    settled_usd: float = Field(ge=0, le=1e15)
    reserve_usd: float = Field(ge=0, le=1e15)
    lot: int = Field(ge=1, strict=True)
    sessions: int = Field(ge=0, le=10, strict=True,
        description="Sale settlement lag in eligible sessions, not plan length. For US listed equities the standard is T+1 from 2024-05-28; use 1 for that sourced basis. Other values require an explicit different settlement assumption.")
    source: Text
    periods: list[Flow] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def one_scope(self):
        if bool(self.listing) == bool(self.listings) or len(set(self.listings)) != len(self.listings):
            raise ValueError("choose listing or distinct listings for one account")
        return self


def schedules(items, snapshot, book, plan, candidates, caps=None, *, target_source="requested_targets"):
    from src.paper.calendar import sale_release, session, next_session, local_day
    from src.paper.prices import normalize
    from src.paper.rebalance import _round
    from src.research_lab.funding import settlement_lag

    accounts = {f"account_{i}": a for i, a in enumerate(snapshot["accounts"], 1)}
    singles = [v.listing for v in items if v.listing]
    if len({v.account for v in items}) != len(items) or len(set(singles)) != len(singles):
        raise ValueError("one account per target and one target per account")
    receipts = set()
    rows = []
    for d in items:
        if d.listings:
            from .review_flow_account import shared_schedule

            rows.extend(shared_schedule(d, snapshot, book, plan, candidates, caps))
            continue
        a = accounts.get(d.account)
        if not a or d.settled_usd > float(a.get("cash_usd") or 0) or d.listing not in plan.targets:
            raise ValueError("select a captured account, available cash and target")
        new = next(
            (r for r in candidates if r["id"] == d.listing and r["account"] == d.account and not r["gaps"]), None
        )
        lots = [(pos, r) for pos, r in zip(snapshot["positions"], book["rows"]) if r["id"] == d.listing]
        floor = 0
        if new:
            if d.lot != new["lot"] or d.settled_usd > new["settled_usd"]:
                raise ValueError("use candidate account limits")
            symbol, unit, held, floor = new["symbol"], new["unit_usd"], 0, new["minimum_fee_usd"]
        elif len(lots) == 1 and lots[0][0]["source_id"] == a["source_id"]:
            pos, r = lots[0]
            symbol, held = r["symbol"], float(pos["quantity"])
            unit = r["usd"] / held
        else:
            raise ValueError("target crosses accounts or lacks a quote")
        _, market = normalize(symbol)
        captured = local_day(market, datetime.fromisoformat(snapshot["created_at"]))
        periods = {}
        if len({p.id for p in d.periods}) != len(d.periods):
            raise ValueError("duplicate plan id")
        for p in d.periods:
            if (
                (p.actual_day is None) != (p.actual_usd is None)
                or bool(p.actual_day) != bool(p.receipt)
                or (d.account, p.receipt) in receipts
            ):
                raise ValueError("supply a distinct dated receipt")
            if p.receipt:
                receipts.add((d.account, p.receipt))
            day = p.actual_day or p.day
            if day <= captured or not session(market, day):
                raise ValueError("choose future exchange sessions after the snapshot")
            periods.setdefault(day, []).append(p)
        if (max(periods) - captured).days > 730:
            raise ValueError("choose up to two years")
        for path in ("once", "staged"):
            cash = d.settled_usd
            qty = held
            pending = {}
            external = cost = turnover = 0.0
            current = session(market, min(periods))
            while current.day <= max(periods) or pending:
                day = current.day
                release = pending.pop(day, 0.0)
                cash += release
                entries = periods.get(day, [])
                p = entries[0] if entries else None
                flow = fee = signed = shortfall = 0.0
                due = None
                if p:
                    flow = sum(v.actual_usd if v.receipt else v.amount_usd for v in entries)
                    if flow > 0:
                        cash += flow
                    external += max(flow, 0)
                    total = snapshot["totals"]["usd"] + external - cost + min(flow, 0)
                    if total <= 0:
                        raise ValueError("withdrawal exceeds assets")
                    desired = total * plan.targets[d.listing] - qty * unit
                    if path == "once" and day != min(periods):
                        desired = 0.0
                    balance = cash - d.reserve_usd + min(flow, 0)
                    if desired > 0:
                        desired = max(0, min(desired, balance - floor, balance / (1 + plan.fee_bps / 10000)))
                    elif plan.no_sell or plan.new_cash is not None:
                        desired = 0.0
                    room = max(0, plan.turnover_limit * total - turnover)
                    size = _round(
                        SimpleNamespace(symbol=symbol, market=market),
                        Decimal(str(min(abs(desired), room))) / Decimal(str(unit)),
                        {symbol: d.lot},
                        multiple=d.lot,
                    )
                    signed = size if desired > 0 else -min(qty, size)
                    fee = max(floor, abs(signed) * unit * plan.fee_bps / 10000) if signed else 0.0
                    if signed < 0:
                        lag = settlement_lag({str(captured): d.sessions}, market, day)
                        due = sale_release(market, current, lag).day
                        amount = -signed * unit - fee
                        if due == day:
                            cash += amount
                        else:
                            pending[due] = pending.get(due, 0) + amount
                    else:
                        cash -= signed * unit + fee
                    qty += signed
                    cost += fee
                    turnover += abs(signed) * unit
                    if flow < 0:
                        shortfall = max(0, d.reserve_usd - flow - cash)
                        if not shortfall:
                            cash += flow
                            external += flow
                nav = snapshot["totals"]["usd"] + external - cost
                rows.append(
                    dict(
                        account=d.account,
                        listing=d.listing,
                        plan=path,
                        day=str(day),
                        reference=" · ".join(v.id for v in entries) if entries else None,
                        receipt=" · ".join(v.receipt for v in entries if v.receipt) if entries else None,
                        entries=[v.model_dump(mode="json") for v in entries],
                        flow=flow,
                        quantity=signed,
                        fee=fee,
                        fees=cost,
                        release=release,
                        due=str(due) if due else None,
                        settled_usd=cash,
                        unsettled=sum(pending.values()),
                        shortfall=shortfall,
                        deviation=abs(qty * unit / nav - plan.targets[d.listing]),
                        reason="cash_shortfall" if shortfall else "min_cash" if cash < d.reserve_usd else None,
                    )
                )
                current = next_session(market, day + timedelta(days=1))
    return dict(rows=rows, **(dict(scope="local_funding_scenarios", plans_independent=True,
                                   quote_basis="constant_snapshot", target_source=target_source,
                                   target_weights=dict(plan.targets)) if any(d.listings for d in items) else {}))
