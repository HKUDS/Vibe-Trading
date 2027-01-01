"""Constant-quote account cash scenarios using the existing whole-lot planner."""

from copy import deepcopy
from datetime import datetime, timedelta
from math import lcm

from src.paper.calendar import local_day, next_session, sale_release, session
from src.paper.fees import decimal
from src.paper.prices import normalize
from src.research_lab.funding import settlement_lag


def shared_schedule(d, snapshot, book, plan, candidates, caps):
    """Compare one-time and staged drafts against one actual settled cash pool.

    Planned cash enters a projection on its scheduled date, never before. A
    dated receipt replaces that plan; neither path writes to a Paper account.
    The original whole-lot optimizer enforces the frozen allocation constraints.
    Sale proceeds remain unavailable until the existing settlement calendar says
    otherwise. This function never enqueues or matches an order.
    """
    from .review_alternative import alternative

    if len(snapshot["accounts"]) != 1 or d.account != "account_1":
        raise ValueError("shared cash requires one captured account; do not net funds across accounts")
    account = snapshot["accounts"][0]
    opening_cash = decimal(account.get("cash_usd") or 0)
    if decimal(d.settled_usd) > opening_cash:
        raise ValueError("select captured settled cash")
    if set(d.listings) - plan.targets.keys() or "CASH" in d.listings:
        raise ValueError("select quoted equity targets for shared cash")
    held = {}
    units = {}
    choices = {}
    for pos, row in zip(snapshot["positions"], book["rows"], strict=True):
        key = row["id"]
        if (key in held or pos["source_id"] != account["source_id"]
                or row["kind"] not in ("stock", "equity", "etf") or float(pos["quantity"]) <= 0):
            raise ValueError("shared cash needs unambiguous long equity lots in one account")
        symbol, market = normalize(row["symbol"])
        if market != "us":
            raise ValueError("shared cash currently requires one US exchange calendar")
        held[key] = int(decimal(pos["quantity"]))
        if held[key] != decimal(pos["quantity"]):
            raise ValueError("shared cash requires whole shares")
        units[key] = decimal(row["usd"]) / held[key]
        choices[key] = dict(id=key, symbol=symbol, market=market, lot=d.lot, unit_usd=float(units[key]),
                            minimum_fee_usd=0, account=d.account, settled_usd=d.settled_usd, gaps=[])
    for candidate in candidates:
        if candidate["id"] not in d.listings:
            continue
        if candidate["account"] != d.account or candidate["gaps"] or candidate["market"] != "us":
            raise ValueError("use verified candidates from this account and calendar")
        choices[candidate["id"]] = dict(candidate, lot=lcm(d.lot, candidate["lot"]))
        units[candidate["id"]] = decimal(candidate["unit_usd"])
        held.setdefault(candidate["id"], 0)
    if set(d.listings) - choices.keys():
        raise ValueError("shared target lacks a verified account quote")
    captured = local_day("us", datetime.fromisoformat(snapshot["created_at"]))
    grouped, receipts, ids = {}, set(), set()
    for flow in d.periods:
        if flow.id in ids:
            raise ValueError("duplicate plan id")
        ids.add(flow.id)
        if ((flow.actual_day is None) != (flow.actual_usd is None)
                or bool(flow.actual_day) != bool(flow.receipt) or flow.receipt and flow.receipt in receipts):
            raise ValueError("supply a distinct dated receipt")
        if flow.receipt:
            receipts.add(flow.receipt)
        effective = flow.actual_day or flow.day
        if effective <= captured or not session("us", effective):
            raise ValueError("choose future exchange sessions after the snapshot")
        grouped.setdefault(effective, []).append(flow)
    if (max(grouped) - captured).days > 730:
        raise ValueError("choose up to two years")
    amounts = {day: sum((decimal(f.actual_usd if f.receipt else f.amount_usd) for f in flows), decimal(0))
               for day, flows in grouped.items()}
    outputs = []
    for path in ("once", "staged"):
        cash, quantities = decimal(d.settled_usd), dict(held)
        unavailable = opening_cash - cash
        pending = {}
        fees = turnover = bought = decimal(0)
        outstanding = decimal(0)
        current = next_session("us", captured + timedelta(days=1))
        first_day = current.day
        while current.day <= max(grouped) or pending:
            day = current.day
            release = pending.pop(day, decimal(0))
            cash += release
            entries = grouped.get(day, [])
            flow = amounts.get(day, decimal(0))
            credited = max(flow, decimal(0))
            cash += credited
            requested = max(-flow, decimal(0))
            withdrawal = min(requested, max(decimal(0), cash - decimal(d.reserve_usd)))
            cash -= withdrawal
            outstanding += requested - withdrawal
            future = sum((max(-amount, decimal(0)) for stamp, amount in amounts.items() if stamp > day), decimal(0))
            protected = decimal(d.reserve_usd) + future + outstanding
            nav_before = cash + unavailable + sum(pending.values(), decimal(0)) + sum(
                (quantities[key] * unit for key, unit in units.items()), decimal(0))
            if nav_before <= 0:
                raise ValueError("withdrawal exceeds assets")
            trades, reason = [], None
            fee = decimal(0)
            due = None
            if (path == "once" and day == first_day) or (path == "staged" and entries):
                weights = {key: float(quantities[key] * unit / nav_before) for key, unit in units.items()}
                weights["CASH"] = float((cash + unavailable + sum(pending.values(), decimal(0))) / nav_before)
                targets = dict(plan.targets)
                for key in units.keys() - set(d.listings):
                    targets[key] = weights[key]
                targets["CASH"] = 1 - sum(v for key, v in targets.items() if key != "CASH")
                available = max(decimal(0), cash - protected)
                draft = deepcopy(snapshot)
                draft["totals"]["usd"] = float(nav_before)
                draft["created_at"] = snapshot["created_at"]  # Frozen quote/evidence cutoff, not a future live quote.
                local_choices = [dict(choices[key], settled_usd=float(available)) for key in d.listings]
                altered = plan.model_copy(update=dict(targets=targets,
                    turnover_limit=float(max(decimal(0), decimal(plan.turnover_limit) * nav_before - turnover) / nav_before),
                    new_cash=float(max(decimal(0), decimal(plan.new_cash) - bought)) if plan.new_cash is not None else None))
                before = sum(float(quantities[key] * unit) * plan.shocks.get(key, 0)
                             for key, unit in units.items()) if plan.shocks else None
                allocation = dict(nav=float(nav_before), before=before, rows=[dict(id=key, current=value, target=targets.get(key, 0))
                                                               for key, value in weights.items()], plans=[])
                result = alternative(altered, book, allocation, draft, local_choices, caps)
                if result["status"] != "feasible":
                    reason = result["status"] + ": " + str(result.get("reason", result.get("violations", [])))
                elif any(r["quantity"] and r["id"] not in d.listings for r in result["rows"]):
                    reason = "unselected_target_required"
                else:
                    for row in result["rows"]:
                        qty = row["quantity"]
                        if not qty:
                            continue
                        key = row["id"]
                        amount, cost = abs(qty) * units[key], decimal(row["fee"])
                        if qty < 0:
                            lag = settlement_lag({str(captured): d.sessions}, "us", day)
                            due = sale_release("us", current, lag).day
                            proceeds = amount - cost
                            if due == day:
                                cash += proceeds
                            else:
                                pending[due] = pending.get(due, decimal(0)) + proceeds
                        else:
                            if amount + cost > cash - protected:
                                raise ValueError("shared cash overspent; sale proceeds are not settled")
                            cash -= amount + cost
                            bought += amount + cost
                        quantities[key] += qty
                        if quantities[key] < 0:
                            raise ValueError("shared cash cannot short an equity holding")
                        fee += cost
                        turnover += amount
                        trades.append(dict(id=key, quantity=qty, price=float(units[key]), fee=float(cost),
                                           due=str(due) if qty < 0 else None))
            fees += fee
            nav = cash + unavailable + sum(pending.values(), decimal(0)) + sum(
                (quantities[key] * unit for key, unit in units.items()), decimal(0))
            if abs(nav - (nav_before - fee)) > decimal("0.00000001"):
                raise ValueError("shared cash and inventory do not reconcile")
            weights = {key: float(quantities[key] * unit / nav) for key, unit in units.items()}
            weights["CASH"] = float((cash + unavailable + sum(pending.values(), decimal(0))) / nav)
            outputs.append(dict(account=d.account, listing="ACCOUNT", listings=d.listings,
                plan=path, day=str(day), source=d.source, reference=" · ".join(v.id for v in entries) or None,
                receipt=" · ".join(v.receipt for v in entries if v.receipt) or None,
                entries=[v.model_dump(mode="json") for v in entries], flow=float(flow),
                flow_basis="receipt" if entries and all(v.receipt for v in entries) else "planned_projection" if entries else None,
                credited=float(credited), withdrawn=float(withdrawal), pending_withdrawal=float(outstanding),
                trades=trades, holdings=quantities.copy(), weights=weights, nav=float(nav),
                quantity=0, fee=float(fee), fees=float(fees), release=float(release), due=str(due) if due else None,
                settled_usd=float(cash), unsettled=float(sum(pending.values(), decimal(0))),
                reserve_usd=float(protected), shortfall=float(outstanding),
                deviation=sum(abs(weights.get(k, 0) - v) for k, v in plan.targets.items()) / 2,
                target_basis="account_nav", quote_basis="constant_snapshot", method="existing_whole_lot_alternative",
                reason=reason or ("cash_shortfall" if outstanding else "min_cash" if cash < decimal(d.reserve_usd) else None)))
            current = next_session("us", day + timedelta(days=1))
    return outputs
