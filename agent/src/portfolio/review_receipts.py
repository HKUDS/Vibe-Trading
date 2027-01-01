"""Read-only reconciliation of asset transfers and future cash. Nothing is submitted."""

from datetime import date, timedelta
from typing import Literal
from pydantic import Field
from .review_market import Evidence, Price, Money, Text, Currency, identity
from .review_flows import Flow


class Leg(Evidence):
    account: Text
    source: Text
    receipt: Text
    day: date
    symbol: Text
    currency: Currency
    quantity: Price
    fx: Price | None = None
    fee: Money = Field(ge=0)


class Transfer(Evidence):
    reference: Text
    lot: Text
    origin: Leg
    destination: Text
    received: list[Leg] = Field(default_factory=list, max_length=100)
    lot_quantity: Price
    lot_cost: Money | None = Field(default=None, ge=0)
    ratio: Price = 1.0
    action_source: str = ""
    confirmed: bool = False


def transfers(items):
    seen = {}
    used = {}
    rows = []
    for item in items:
        x = item.origin
        if item.destination == x.account or not identity(x.symbol, x.currency):
            raise ValueError("select distinct accounts and a qualified listing")
        key = (x.account, x.receipt)
        if key in seen:
            if seen[key] != item:
                raise ValueError("conflicting source receipt")
            continue
        seen[key] = item
        k = x.account, x.symbol, item.lot
        qty, total, cost = used.get(k, (0, item.lot_quantity, item.lot_cost))
        if qty + x.quantity > total + 1e-9 or total != item.lot_quantity or cost != item.lot_cost:
            raise ValueError("lot already transferred or changed")
        used[k] = qty + x.quantity, total, cost
        legs = [x]
        for y in item.received:
            if y.account != item.destination or y.day < x.day or not identity(y.symbol, y.currency):
                raise ValueError("check receiving receipt")
            k = y.account, y.receipt
            if k in seen:
                if seen[k] != (key, y):
                    raise ValueError("conflicting destination receipt")
                continue
            seen[k] = (key, y)
            if (x.symbol != y.symbol or item.ratio != 1) and not item.action_source:
                raise ValueError("attach dated name or split evidence")
            legs.append(y)
        if any(v.currency == "USD" and v.fx not in (None, 1) for v in legs):
            raise ValueError("USD receipts require USD/USD = 1")
        arrived = sum(v.quantity for v in legs[1:])
        pending = x.quantity * item.ratio - arrived
        if pending < -1e-8:
            raise ValueError("excess destination quantity")
        verified = item.confirmed and bool(arrived)
        rows.append(
            dict(
                reference=item.reference,
                lot=item.lot,
                origin=x.account,
                destination=item.destination,
                symbol=x.symbol,
                received=arrived,
                in_transit=max(0, pending),
                statements=[v.model_dump(mode="json") for v in legs],
                receipts=[v.receipt for v in legs],
                sources=[v.source for v in legs],
                cost_usd=cost * arrived * x.fx / total / item.ratio if verified and cost is not None and x.fx else None,
                fees_usd=sum(v.fee * v.fx for v in legs) if all(v.fx for v in legs) else None,
                status="pending_review" if not verified else "partial" if pending > 1e-8 else "matched",
            )
        )
    return dict(rows=rows, scope="read_only")


class Entitlement(Evidence):
    event: Text
    source: Text
    kind: Literal["interest", "dividend"]
    symbol: Text
    status: Literal["forecast", "announced", "receivable"]
    ex: date
    pay: date | None = None
    eligible: float | None = Field(default=None, ge=0)
    unit_amount: Price
    currency: Currency


class Receipt(Evidence):
    event: Text
    receipt: Text
    source: Text
    currency: Currency
    amount: Price
    at: date
    fx: Price


class Calendar(Evidence):
    account: Text
    scope_note: Text | None = Field(default=None, description="User description of this budget only. Does not change balances.")
    as_of: date
    horizon: Literal[30, 90]
    settled_usd: Money = Field(ge=0)
    reserved_usd: Money = Field(default=0, ge=0)
    margin_usd: Money = Field(default=0, ge=0)
    events: list[Entitlement] = Field(max_length=200)
    receipts: list[Receipt] = Field(default_factory=list, max_length=200)
    periods: list[Flow] = Field(max_length=100)


def calendar(d, snapshot=None):
    from src.paper.calendar import local_day
    from datetime import datetime

    captured = local_day("us", datetime.fromisoformat(snapshot["created_at"])) if snapshot else None
    claims = {}
    seen = {}
    entries = []
    amounts = {}
    early = set()
    end = d.as_of + timedelta(days=d.horizon)
    for e in d.events:
        prior = claims.setdefault(e.event, e)
        if prior.pay != e.pay or (e.pay and e.pay < e.ex):
            raise ValueError("conflicting entitlement payment dates. Check ex and pay against the issuer notice.")
        if prior != e:
            raise ValueError("conflicting entitlement")
    for v in d.receipts:
        e = claims.get(v.event)
        if not e or v.currency != e.currency or v.at < e.ex or e.currency == "USD" and v.fx != 1:
            raise ValueError("verify currency, ex date and receipt")
        if v.receipt in seen:
            if seen[v.receipt] != v:
                raise ValueError("conflicting receipt")
            continue
        seen[v.receipt] = v
        if v.at > d.as_of:
            continue
        if e.pay and v.at < e.pay:
            early.add(v.event)
        amounts[v.event] = amounts.get(v.event, 0) + v.amount
        entries.append((v.at, 0, v.receipt, v.amount * v.fx, True))
    plans = {}
    for f in d.periods:
        if plans.setdefault(f.id, f) != f or (f.actual_day is None) != (f.actual_usd is None):
            raise ValueError("conflicting plan")
    for f in plans.values():
        if f.actual_day:
            if not f.receipt:
                raise ValueError("missing receipt")
            if f.receipt in seen:
                v = seen[f.receipt]
                if not isinstance(v, Receipt) or v.at != f.actual_day or abs(v.amount * v.fx - f.actual_usd) > 1e-8:
                    raise ValueError("receipt already used")
                continue
            seen[f.receipt] = f
            if f.actual_day <= d.as_of:
                entries.append((f.actual_day, 0, f.receipt, f.actual_usd, True))
        else:
            entries.append((f.day, 1, f.id, f.amount_usd, False))
    events = []
    for e in claims.values():
        due = e.eligible * e.unit_amount if e.eligible is not None else None
        paid = amounts.get(e.event, 0.0)
        if due is not None and paid > due + 1e-8:
            raise ValueError("overpaid claim")
        if e.ex > end:
            continue
        if e.ex < d.as_of and e.pay and e.pay < d.as_of and due is not None and paid >= due and e.event not in early:
            continue
        events.append(
            dict(
                payment_date="known" if e.pay else "unknown",
                before_pay_date=e.event in early,
                event=e.event,
                symbol=e.symbol,
                source=e.source,
                status=e.status,
                ex=str(e.ex),
                pay=str(e.pay) if e.pay else None,
                currency=e.currency,
                expected=due,
                received=paid,
                receivable=due - paid if due is not None and e.ex <= d.as_of and e.status != "forecast" else None,
                late=bool(e.pay and e.pay < d.as_of and due and paid < due),
            )
        )
    balance = d.settled_usd
    rows = []
    protected = d.reserved_usd + d.margin_usd
    for day, _, ref, amount, settled in sorted(entries):
        if day > end:
            continue
        before = balance - protected
        if settled or amount < 0:
            balance += amount
        rows.append(
            dict(
                day=str(day),
                account=d.account,
                receipt=ref,
                amount=amount,
                status="settled" if settled else "planned",
                available=max(0, balance - protected),
                shortfall=max(0, -amount - max(0, before)) if amount < 0 else 0,
            )
        )
    funding = [
        dict(
            id="income-" + v.receipt,
            day=str(v.at),
            amount_usd=v.amount * v.fx,
            actual_day=str(v.at),
            actual_usd=v.amount * v.fx,
            receipt=v.receipt,
        )
        for v in seen.values()
        if isinstance(v, Receipt) and v.at <= d.as_of
    ]
    funding.extend(
        f.model_dump(mode="json")
        for f in plans.values()
        if (f.actual_day or f.day) <= end and (not f.receipt or not isinstance(seen.get(f.receipt), Receipt))
    )
    archived = []
    if captured:
        if d.account not in {f"account_{i}" for i in range(1, len(snapshot["accounts"]) + 1)}:
            raise ValueError("verify calendar account")
        archived = [v for v in funding if (v.get("actual_day") or v["day"]) <= str(captured)]
        funding = [v for v in funding if v not in archived]
    return dict(
        archived=archived,
        captured=str(captured) if captured else None,
        funding=funding,
        rows=rows,
        events=events,
        account=d.account,
        **({"scope_note": d.scope_note} if d.scope_note else {}),
        through=str(end),
        scope="opening_cash_before_receipts",
    )
