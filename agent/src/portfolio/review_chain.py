"""Long-only quoted options replay, with theoretical values shown separately."""

from datetime import date
from typing import Literal
from pydantic import AwareDatetime, Field
from .review_market import Evidence, Text, Price, identity
from .review_scenarios import Settlement, settlement


class Quote(Evidence):
    contract: Text
    expiry: date
    strike: Price
    kind: Literal["call", "put"]
    multiplier: int = Field(gt=0, le=100000, strict=True)
    delivery: Literal["cash", "physical", "unknown"]
    listed: AwareDatetime
    received: AwareDatetime
    bid: float | None = Field(default=None, ge=0)
    ask: Price | None = None
    iv: Price | None = None


class Mark(Evidence):
    at: AwareDatetime
    spot: Price
    quotes: list[Quote] = Field(max_length=1000)


class Chain(Evidence):
    symbol: Text
    source: Text
    kind: Literal["call", "put"]
    minimum_days: int = Field(ge=0, le=3650)
    roll_days: int = Field(ge=0, le=3650)
    quantity: int = Field(ge=1, le=10000, strict=True)
    cash: float = Field(ge=0)
    rate: float = Field(ge=-1, le=1)
    fee: float = Field(ge=0)
    freshness_minutes: int = Field(ge=1, le=1440)
    marks: list[Mark] = Field(min_length=1, max_length=500)


def replay(d):
    from src.quantlib.options import bs_price
    from src.paper.calendar import local_day, session

    if not identity(d.symbol, "USD") or not d.symbol.endswith(".US") or d.minimum_days <= d.roll_days:
        raise ValueError("choose a US listing and later roll tenor")
    cash = d.cash
    holding = last = None
    rows = []
    terms = {}
    shares = 0
    for m in d.marks:
        day = local_day("us", m.at)
        s = session("us", day)
        if not s or not s.opens <= m.at <= s.closes or last and m.at <= last:
            raise ValueError("order regular session observations")
        last = m.at
        quotes = {}
        for q in m.quotes:
            if (
                q.received > m.at
                or q.listed > q.received
                or (m.at - q.received).total_seconds() > 60 * d.freshness_minutes
            ):
                continue
            key = (q.kind, q.strike, q.expiry, q.multiplier, q.delivery, q.listed)
            if terms.setdefault(q.contract, key) != key or q.contract in quotes:
                raise ValueError("ambiguous contract version")
            if q.bid is not None and q.ask is not None and q.bid > q.ask:
                raise ValueError("crossed quote")
            quotes[q.contract] = q
        candidates = [q for q in quotes.values() if q.kind == d.kind and (q.expiry - day).days >= d.minimum_days]
        chosen = min(candidates, key=lambda q: (q.expiry, abs(q.strike - m.spot), q.contract), default=None)

        def record(action, q=None, price=None, reason=None, **results):
            theoretical = (
                bs_price(m.spot, q.strike, (q.expiry - day).days / 365, d.rate, q.iv, q.kind)
                if q and q.iv and day < q.expiry
                else None
            )
            rows.append(
                dict(
                    at=m.at.isoformat(),
                    action=action,
                    contract=q and q.contract,
                    bid=q and q.bid,
                    ask=q and q.ask,
                    price=price,
                    theoretical=theoretical,
                    cash=cash,
                    shares=shares,
                    reason=reason,
                    **results,
                )
            )

        if holding:
            v = holding
            q = quotes.get(v.contract)
            if day > v.expiry:
                record("unknown", reason="missing_expiry")
                break
            if day == v.expiry and m.at == s.closes:
                delivery = settlement(
                    Settlement(
                        contract=v.contract,
                        symbol=d.symbol,
                        currency="USD",
                        kind=v.kind,
                        strike=v.strike,
                        expiry=v.expiry,
                        delivery=v.delivery,
                        verified_at=v.received,
                        multiplier=v.multiplier,
                        contracts=d.quantity,
                        spot=m.spot,
                        cash=cash,
                        shares=shares,
                        source=d.source,
                    )
                )
                if delivery.get("reason"):
                    record("unknown", reason=delivery["reason"])
                    break
                cash = delivery["cash_after"]
                shares = delivery["shares_after"]
                record("expiry", outcome=delivery["outcome"], gaps=delivery["gaps"], reference=v.contract)
                holding = None
                if delivery["gaps"]:
                    break
            elif not q or not q.bid or not q.ask:
                record("unknown", q, reason="missing_quote")
                continue
            elif (v.expiry - day).days <= d.roll_days and chosen and chosen.ask and chosen.bid:
                cash += q.bid * d.quantity * q.multiplier - d.fee
                record("sell", q, q.bid)
                holding = None
            else:
                record("hold", q)
                continue
        if not chosen or not chosen.ask or not chosen.bid:
            record("unknown", chosen, reason="missing_quote")
            continue
        cost = chosen.ask * d.quantity * chosen.multiplier + d.fee
        if cash < cost:
            record("blocked", chosen, reason="insufficient_cash")
            continue
        cash -= cost
        holding = chosen
        record("buy", chosen, chosen.ask)
    return dict(
        rows=rows,
        source=d.source,
        currency="USD",
        symbol=d.symbol,
        cash=cash,
        shares=shares,
        contract=holding and holding.contract,
    )
