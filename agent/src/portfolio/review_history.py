"""Effective listings and gross corporate cash for local raw-fill histories."""

from contextlib import closing
from datetime import date
from decimal import Decimal
import sqlite3
from types import SimpleNamespace
from typing import Literal
from pydantic import Field
from src.factors.universe_history import Action
from .review_market import Currency, Evidence, Fraction, Price, Text, identity


class Listing(Evidence):
    symbol: Text
    security: Text
    start: date
    end: date
    source: Text


class Change(Evidence):
    day: date
    kind: Literal["rename", "exchange", "spinoff"]
    before: Text
    after: Text
    ratio: Price
    cash: float = Field(ge=0, strict=True)
    source: Text
    cost_share: Fraction | None = None


class History(Evidence):
    security: Text
    currency: Currency
    source: Text
    through: date
    adjustment: Literal["raw"]
    listings: list[Listing] = Field(min_length=1, max_length=100)
    actions: list[Action] = Field(default_factory=list, max_length=500)
    changes: list[Change] = Field(default_factory=list, max_length=100)
    prior_close: dict[date, Price] = Field(default_factory=dict)


def history(case, imported):
    """Use Paper ex-date terms and raw executions, keeping unknown basis separate."""
    from backtest.action_history import load_actions
    from src.paper.ledger import Ledger
    from src.paper.corporate import reference_close
    from src.paper.calendar import local_day
    from src.paper.prices import normalize

    listings = sorted(case.listings, key=lambda r: r.start)
    for i, r in enumerate(listings):
        if (
            not identity(r.symbol, case.currency)
            or r.end < r.start
            or any((r.symbol == a.symbol or r.security == a.security) and a.end >= r.start for a in listings[:i])
        ):
            raise ValueError("ambiguous_listing_interval")

    def resolve(symbol, day):
        found = [r for r in listings if r.symbol == symbol and r.start <= day <= r.end]
        if len(found) != 1:
            raise ValueError("listing_not_effective")
        return found[0].security

    def stamp(e):
        from datetime import datetime

        return local_day(normalize(e["symbol"])[1], datetime.fromisoformat(e["at"]))

    if imported and (imported["conflicts"] or imported["currency"] != case.currency):
        raise ValueError("import_conflict")
    timeline = []
    for e in (imported or {}).get("rows", []):
        if e["event"] != "fill":
            continue
        day = stamp(e)
        if day <= case.through:
            security = resolve(e["symbol"], day)
            e["security"] = security
            if security == case.security:
                timeline.append((day, 1, e))
    actions = [
        a
        for a in case.actions
        if date.fromisoformat(a.day) <= case.through and resolve(a.symbol, date.fromisoformat(a.day)) == case.security
    ]
    changes = [r for r in case.changes if r.day <= case.through]
    selected = [r for r in listings if r.security == case.security and r.start <= case.through]
    if not selected:
        raise ValueError("missing_security")
    for a, b in zip(selected, selected[1:]):
        if (
            len(
                [
                    r
                    for r in changes
                    if r.kind != "spinoff" and (r.before, r.after, r.day) == (a.symbol, b.symbol, b.start)
                ]
            )
            != 1
        ):
            raise ValueError("missing_identity_link")
    links = {(a.symbol, b.symbol, b.start) for a, b in zip(selected, selected[1:])}
    for r in changes:
        if r.kind == "spinoff":
            if resolve(r.before, r.day) != case.security or resolve(r.after, r.day) == case.security:
                raise ValueError("invalid_distribution")
        elif (r.before, r.after, r.day) not in links or r.kind == "rename" and (r.ratio != 1 or r.cash):
            raise ValueError("invalid_identity_link")
    timeline.extend((date.fromisoformat(a.day), 0, a) for a in actions)
    timeline.extend((r.day, 0, r) for r in changes)
    if len({d for d, n, _ in timeline if not n}) != len(actions) + len(changes):
        raise ValueError("ambiguous_action_sequence")
    with closing(sqlite3.connect(":memory:")) as db:
        Ledger(db)
        load_actions(db, {"corporate_actions": [a.model_dump() for a in actions]})
        qty = cash = receivable = basis = 0
        closed = False
        rows = []
        splits = {}
        unknown = False
        for day, kind, e in sorted(timeline, key=lambda t: t[:2]):
            if closed:
                raise ValueError("activity_after_delisting")
            if kind:
                sign = 1 if e["side"] == "buy" else -1
                if sign < 0 and e["quantity"] > qty:
                    raise ValueError("opening_inventory_required")
                if sign < 0:
                    basis *= 1 - e["quantity"] / qty
                else:
                    basis += e["quantity"] * e["price"] + e["fee"]
                qty += sign * e["quantity"]
                rows.append(dict(day=str(day), event="fill", symbol=e["symbol"], id=e["id"], remaining=qty))
                continue
            if isinstance(e, Change):
                child = e.kind == "spinoff"
                event = dict(
                    day=str(day),
                    event=e.kind,
                    symbol=e.before,
                    after=e.after,
                    source=e.source,
                    ratio=e.ratio,
                    cash=qty * e.cash,
                )
                if child:
                    unknown |= e.cost_share is None
                    event.update(
                        distributed=qty * e.ratio,
                        basis=None if unknown else basis * e.cost_share,
                        reason="unknown_basis" if unknown else None,
                    )
                    if not unknown:
                        basis *= 1 - e.cost_share
                else:
                    qty *= e.ratio
                    splits[str(day)] = e.ratio
                    if e.cash:
                        unknown = True
                cash += event["cash"]
            else:
                amount = qty * float(e.cash)
                event = dict(
                    day=str(day),
                    symbol=e.symbol,
                    event="delist" if e.delist else "action",
                    ratio=float(e.ratio),
                    cash=amount,
                    pay_date=e.pay_date,
                )
                if day in case.prior_close and not e.delist:
                    prior = SimpleNamespace(close=Decimal(str(case.prior_close[day])))
                    event["reference"] = float(reference_close(db, e.symbol, day, prior))
                if not e.delist and e.cash and (not e.pay_date or e.pay_date > str(case.through)):
                    receivable += amount
                    if not e.pay_date:
                        event["reason"] = "unknown_pay_date"
                else:
                    cash += amount
                if e.delist:
                    closed = True
                    qty = basis = 0
                else:
                    qty *= float(e.ratio)
                    splits[str(day)] = float(e.ratio)
            rows.append(dict(**event, remaining=qty))
    return dict(
        security=case.security,
        symbol=selected[-1].symbol,
        through=str(case.through),
        currency=case.currency,
        source=case.source,
        listings=[r.model_dump(mode="json") for r in listings],
        rows=rows,
        remaining=qty if imported else None,
        cash=cash if imported else None,
        receivable=receivable if imported else None,
        basis=None if unknown or not imported else basis,
        basis_method="weighted_average",
        splits=splits,
        closed=closed,
    )
