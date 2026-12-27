"""Read-only reconciliation of asset transfers and future cash. Nothing is submitted."""

from datetime import date
from pydantic import Field
from .review_market import Evidence, Price, Money, Text, Currency, identity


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
