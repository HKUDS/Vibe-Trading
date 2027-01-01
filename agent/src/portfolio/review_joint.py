"""Scenario revaluation of a captured account plus a hypothetical options overlay."""

from datetime import datetime, timedelta
from decimal import Decimal
from pydantic import Field
from .review_market import Evidence, Text, Money, Currency, identity
from .review_scenarios import Settlement, settlement


class Overlay(Settlement):
    volatility: float = Field(gt=0, le=10)
    shares: Money = 0
    cash: Money = 0


class Joint(Evidence):
    account: Text
    days: int = Field(ge=0, le=3650, strict=True)
    vol_change: Money
    fx_changes: dict[Currency, Money]
    legs: list[Overlay] = Field(min_length=1, max_length=40)
    rate: float = Field(default=0.05, ge=-1, le=1)


def revalue(d, snapshot, book, plan, allocation, candidates):
    """Share a single collateral ledger across legs. FX changes use USD per local unit."""
    from src.quantlib.option_margin import Exposure, PortfolioMargin, stress_margin
    from .fx import to_usd

    if len(snapshot["accounts"]) != 1 or d.account != "account_1":
        raise ValueError("pin a single account snapshot for combined stress")
    if len({v.contract for v in d.legs}) != len(d.legs):
        raise ValueError("duplicate option")
    if any(v <= -1 or k == "USD" and v for k, v in d.fx_changes.items()):
        raise ValueError("invalid USD quote shock")
    rates = {k: Decimal(str(v)) for k, v in snapshot["fx"]["rates"].items() if v}
    at = datetime.fromisoformat(snapshot["created_at"])
    future = at.date() + timedelta(days=d.days)
    nav = snapshot["totals"]["usd"]
    assets = {r["id"]: r for r in book["rows"] + candidates}
    policy = PortfolioMargin(risk_free_rate=d.rate)
    legs = {}
    gaps = []
    spots = {}
    for v in d.legs:
        key = identity(v.symbol, v.currency)
        if (
            not v.multiplier
            or not v.contracts
            or v.delivery == "unknown"
            or not v.source
            or not v.verified_at
            or v.verified_at > at
            or v.expiry < at.date()
            or v.currency not in rates
            or key not in plan.shocks
            or plan.shocks[key] <= -1
            or v.volatility + d.vol_change <= 0
            or not key
        ):
            gaps.append(v.contract)
            continue
        if spots.setdefault(key, v.spot) != v.spot:
            raise ValueError("one spot per listing")
        if key in assets and assets[key]["currency"] != v.currency:
            raise ValueError("contract currency mismatch")
        legs.setdefault(v.currency, []).append(v)
    rows = []
    for item in allocation["plans"]:
        weights = item["weights"]
        fee = item["fees"] * nav / allocation["nav"]
        net = item.get("weight_basis") == "net"
        size = nav - fee if net else nav
        cash = weights["CASH"] * size - (0 if net else fee)
        equity = equity_fx = option = maintenance = entry = 0.0
        uncovered = gaps.copy()
        deliveries = []
        holdings = {}
        for k, w in weights.items():
            if not w or k == "CASH":
                continue
            r = assets.get(k, {})
            if not r or k not in plan.shocks or r.get("kind", "stock") not in ("stock", "equity", "etf", "fund"):
                uncovered.append(k)
                continue
            c = r["currency"]
            # Attribute FX after the price shock, including their interaction exactly once.
            fx_move = w * size * (1 + plan.shocks[k]) * d.fx_changes.get(c, 0)
            equity_fx += fx_move
            equity += w * size * plan.shocks[k] + fx_move
            if k in spots:
                holdings[k] = w * size / float(to_usd(Decimal(str(spots[k])), c, rates))
        for c, group in legs.items():
            base = float(to_usd(Decimal(1), c, rates))
            fx = base * (1 + d.fx_changes.get(c, 0))
            start = []
            active = []
            terminal = 0.0
            for v in group:
                k = identity(v.symbol, c)
                spot = v.spot * (1 + plan.shocks[k])

                def exposure(price, clock, iv):
                    return Exposure(
                        v.symbol, v.kind, v.strike, (v.expiry - clock).days / 365, price, iv, v.contracts * v.multiplier
                    )

                start.append(exposure(v.spot, at.date(), v.volatility))
                if future < v.expiry:
                    active.append(exposure(spot, future, v.volatility + d.vol_change))
                else:
                    delivery = settlement(v.model_copy(update=dict(spot=spot, shares=holdings.get(k, 0), cash=0)))
                    shares = delivery["shares_delta"]
                    holdings[k] = holdings.get(k, 0) + shares
                    cash += delivery["cash_delta"] * fx
                    terminal += delivery["cash_delta"] + shares * spot
                    deliveries.append(
                        dict(
                            contract=v.contract,
                            expiry=str(v.expiry),
                            currency=c,
                            outcome=delivery["outcome"],
                            shares_delta=shares,
                            cash_delta=delivery["cash_delta"],
                        )
                    )
            initial, _ = stress_margin(start, policy)
            mark, required = stress_margin(active, policy) if active else (0, 0)
            entry += initial * base
            option += (mark + terminal) * fx - initial * base
            maintenance += required * fx
        cash -= entry
        # A stock allocation alone cannot establish post-delivery feasibility.
        # Only absorb floating-point noise at the share boundary.
        missing_stock = [k + " short_stock" for k, n in holdings.items() if n < -1e-9]
        shortfall = max(0, maintenance - cash)
        rows.append(
            dict(
                plan=item["plan"],
                date=str(future),
                feasible=item["feasible"] and not uncovered and not missing_stock and not shortfall,
                equity=equity,
                equity_fx_included=equity_fx,
                options=option,
                pnl=equity + option - fee,
                nav=None if uncovered else nav + equity + option - fee,
                margin=maintenance,
                cash_usd=cash,
                shortfall=shortfall,
                shares_after=holdings,
                deliveries=deliveries,
                gaps=uncovered + missing_stock,
            )
        )
    return dict(rows=rows, account=d.account, as_of=snapshot["created_at"], currency="USD")
