"""Replay dated futures mappings and quoted multi-leg spreads, entirely offline."""

from datetime import date
import re
from typing import Literal
from pydantic import Field, AwareDatetime
from .review_market import Evidence, Text, Money, Price, Fraction
from .review_chain import Quote


class Future(Evidence):
    contract: Text
    received: AwareDatetime
    expiry: date
    bid: Price | None = None
    ask: Price | None = None
    margin: Price


class Mapping(Evidence):
    at: AwareDatetime
    effective: AwareDatetime
    contract: Text
    target: int = Field(ge=-10000, le=10000, strict=True)
    quotes: list[Future] = Field(max_length=100)


class Futures(Evidence):
    continuous: Text
    source: Text
    currency: Literal["USD", "CNY"] = "USD"
    cash: Price
    stale_seconds: int = Field(gt=0, le=86400)
    rows: list[Mapping] = Field(min_length=1, max_length=1000)


def roll(d):
    from backtest.engines.global_futures import GlobalFuturesEngine, _extract_product

    from backtest.engines.china_futures import ChinaFuturesEngine
    from src.market_data import china_delivery
    from zoneinfo import ZoneInfo

    china = d.currency == "CNY"
    engine = ChinaFuturesEngine({}) if china else GlobalFuturesEngine({})

    def valid(contract):
        if china:
            matches = china_delivery(contract)
            return (matches and matches[0]["symbol"] == contract
                    and re.match("[A-Z]+", contract).group() == d.continuous)
        return (_extract_product(contract) == d.continuous
                and re.search(r"[FGHJKMNQUVXZ]\d{1,4}$|\d{4}$", contract)
                and china_delivery(contract) is None)

    out = []
    prior = last = None
    qty = 0
    basis = 0.0
    cash = d.cash
    for m in d.rows:
        if last and m.at <= last or m.effective > m.at:
            raise ValueError("check mapping order and visibility")
        last = m.at
        quotes = {}
        seen = set()
        day = m.at.astimezone(ZoneInfo("Asia/Shanghai")).date() if china else m.at.date()
        if not valid(m.contract):
            raise ValueError("select the same product, currency and listed exchange month")
        for q in m.quotes:
            if q.contract in seen or not valid(q.contract):
                raise ValueError("choose an unambiguous listed month")
            seen.add(q.contract)
            if q.bid and q.ask and q.ask < q.bid:
                raise ValueError("crossed future")
            if 0 <= (m.at - q.received).total_seconds() <= d.stale_seconds and q.expiry >= day:
                quotes[q.contract] = q
        order = []
        if prior and (prior != m.contract or qty * m.target <= 0):
            order.append((prior, -qty, False))
            if m.target:
                order.append((m.contract, m.target, True))
        elif m.target != qty:
            order.append((m.contract, m.target - qty, abs(m.target) > abs(qty)))
        before = cash
        trades = []
        blocked = ""
        for k, amount, opening in order:
            q = quotes.get(k)
            price = (q.ask if amount > 0 else q.bid) if q else None
            if not price:
                blocked = "missing_quote"
                break
            multiplier = engine.get_contract_multiplier(k)
            fee = engine.calc_commission_for_symbol(k, abs(amount), price, opening)
            if engine._pricing_defaults.keys() - {("*", "leverage")}:
                raise ValueError("missing contract specification")
            if opening and cash - fee < q.margin * abs(qty + amount):
                blocked = "margin"
                break
            pnl = 0.0 if opening else -amount * (price - basis) * multiplier
            if opening:
                basis = (qty * basis + amount * price) / (qty + amount)
            cash += pnl - fee
            qty += amount
            prior = k if qty else None
            trades.append(
                dict(contract=k, quantity=amount, price=price, action="open" if opening else "close", pnl=pnl, fee=fee)
            )
        held = quotes.get(prior)
        mark = (held.bid if qty > 0 else held.ask) if held else None
        if prior and not mark:
            blocked = "missing_mark"
        out.append(
            dict(
                at=m.at.isoformat(),
                contract=prior,
                quantity=qty,
                cash=cash,
                change=cash - before,
                trades=trades,
                reason=blocked or None,
                spread=trades[1]["price"] - trades[0]["price"] if len(trades) == 2 else None,
                margin=abs(qty) * held.margin if held else None if qty else 0,
                equity=cash
                if not qty
                else cash + qty * (mark - basis) * engine.get_contract_multiplier(prior)
                if mark
                else None,
            )
        )
        if blocked == "missing_mark":
            break
    return dict(rows=out, source=d.source, scope="local", currency=d.currency)


class Side(Quote):
    venue: Text
    bid_size: int = Field(ge=0)
    ask_size: int = Field(ge=0)


class Leg(Evidence):
    venue: Text
    contract: Text
    quantity: int = Field(ge=-10000, le=10000, strict=True)
    limit: Price


class Instant(Evidence):
    at: AwareDatetime
    quotes: list[Side] = Field(max_length=100)


class Expiration(Evidence):
    day: date
    spot: Price
    shares: int = Field(ge=0)
    cash: Money = Field(ge=0)
    stock_margin: Fraction
    stock_sell: int = Field(ge=0)
    source: Text


class Package(Evidence):
    expiration: Expiration | None = None
    symbol: Text
    source: Text
    spot: Price
    net_limit: Money
    fee: Money = Field(ge=0)
    mode: Literal["atomic", "sequential"]
    stale_seconds: int = Field(ge=0, le=86400)
    legs: list[Leg] = Field(min_length=2, max_length=12)
    marks: list[Instant] = Field(min_length=1, max_length=500)


def spread(d):
    from backtest.options_payoff import OptionLeg, expiry_payoff
    from src.paper.calendar import session, local_day
    import numpy as np

    keys = [(v.venue, v.contract) for v in d.legs]
    if not d.symbol.endswith(".US"):
        raise ValueError("package.symbol needs the US underlying including the .US suffix (e.g. AAPL.US)")
    if len(set(keys)) != len(keys) or any(not v.quantity for v in d.legs):
        raise ValueError("use distinct venue/contract pairs and nonzero signed quantities")
    if d.mode == "atomic" and len(set(v.venue for v in d.legs)) > 1:
        raise ValueError("atomic orders require one venue")
    fills = {}
    rows = []
    specs = {}
    since = prior = None
    paid = 0.0
    for mark in d.marks:
        day = local_day("us", mark.at)
        current = session("us", day)
        if prior and mark.at <= prior or not current or not current.opens <= mark.at <= current.closes:
            raise ValueError("check session order")
        prior = mark.at
        quotes = {}
        for q in mark.quotes:
            key = q.venue, q.contract
            terms = (q.strike, q.kind, q.expiry, q.multiplier, q.delivery, q.listed)
            if key in quotes or specs.setdefault(key, terms) != terms or q.bid is not None and q.ask and q.bid > q.ask:
                raise ValueError("conflicting series")
            if (
                q.listed <= q.received <= mark.at
                and (mark.at - q.received).total_seconds() <= d.stale_seconds
                and day <= q.expiry
            ):
                quotes[key] = q
        ready = {}
        for key, leg in zip(keys, d.legs):
            if key in fills or key not in quotes:
                continue
            q = quotes[key]
            side = leg.quantity > 0
            size, price = (q.ask_size, q.ask) if side else (q.bid_size, q.bid)
            if not price or size < abs(leg.quantity) or (price - leg.limit) * leg.quantity > 1e-8:
                continue
            ready[key] = dict(
                venue=leg.venue,
                contract=leg.contract,
                quantity=leg.quantity,
                price=price,
                cost=price * leg.quantity * q.multiplier,
                fee=abs(leg.quantity) * d.fee,
            )
        total = paid + sum(v["cost"] for v in ready.values())
        complete = len(fills) + len(ready) == len(keys)
        reason = None
        if complete and total > d.net_limit + 1e-8:
            reason = "net_limit"
            ready = {}
        elif not complete and d.mode == "atomic":
            reason = "missing_or_limit"
            ready = {}
        if ready:
            since = since or mark.at
            fills.update(ready)
            paid += sum(v["cost"] for v in ready.values())
        left = [k[1] for k in keys if k not in fills]
        rows.append(
            dict(
                at=mark.at.isoformat(),
                fills=list(ready.values()),
                paid=paid,
                missing=left,
                reason=reason,
                unhedged=[dict(v) for v in fills.values()] if left else [],
                seconds=(mark.at - since).total_seconds() if since else 0,
            )
        )
        if not left:
            break
    outcome = None
    if len(fills) == len(keys) and len({(specs[k][2], specs[k][3]) for k in keys}) == 1:
        legs = [OptionLeg(specs[k][1], specs[k][0], v["quantity"], v["price"]) for k, v in fills.items()]
        result = expiry_payoff(
            legs,
            np.array([0.0, d.spot, 2 * d.spot]),
            entry_spot=d.spot,
            time_to_expiry=1 / 365,
            multiplier=specs[keys[0]][3],
            commission_rate=0.0,
        )
        outcome = (result.payoff - sum(v["fee"] for v in fills.values())).tolist()
    expiration = None
    if x := d.expiration:
        from .review_scenarios import settlement, Settlement

        if not session("us", x.day) or x.day < local_day("us", prior):
            raise ValueError("verify expiry")
        cash = x.cash - paid - sum(v["fee"] for v in fills.values())
        shares = x.shares
        details = []
        for k, v in fills.items():
            strike, kind, expiry, multiplier, delivery, listed = specs[k]
            if expiry != x.day or delivery == "unknown":
                raise ValueError("verify common delivery terms")
            result = settlement(
                Settlement(
                    contract=k[1],
                    symbol=d.symbol,
                    currency="USD",
                    expiry=expiry,
                    source=d.source,
                    verified_at=listed,
                    delivery=delivery,
                    kind=kind,
                    contracts=v["quantity"],
                    multiplier=multiplier,
                    strike=strike,
                    spot=x.spot,
                    shares=shares,
                    cash=cash,
                    stock_margin=x.stock_margin,
                )
            )
            shares, cash = result["shares_after"], result["cash_after"]
            details.append(result)
        margin = abs(shares) * x.spot * x.stock_margin
        gaps = []
        if shares < x.stock_sell:
            gaps.append("short_stock")
        if cash < margin:
            gaps.append("cash_shortfall")
        expiration = dict(
            source=x.source,
            cash_after=cash,
            shares_after=shares,
            margin_after=margin,
            stock_sell=0 if gaps else x.stock_sell,
            gaps=gaps,
            legs=details,
        )
    return dict(
        expiration=expiration,
        rows=rows,
        scope="simulation",
        status="filled" if not left else "unhedged" if fills else "unfilled",
        payoff=outcome,
    )
