"""Aggregate independently settled shadow sleeves with observable FX."""

import json
import re
import zlib
from datetime import datetime, timedelta, UTC
from decimal import Decimal, InvalidOperation

from src.paper.fx import load_rates, _rates
from .comparison import compare, _creation_identity, _valid_opening_pin, _PairedReturns, _GAP_TERMS, _COVERAGE_TERMS, _coverage_summary
from .store import store, get_study, source_origin, study_with_history


def _first_conflict(sources, db, journals, first, last, *, shadow_splits):
    """Compare split ratios and native closes used in the shared interval, including transfer marks."""
    from src.portfolio.attribution import _verify_marks, _split_observations

    observations = {}
    conflict = None

    def observe(market, symbol, day, value, kind="mark"):
        nonlocal conflict
        key = (day, market, symbol, kind)
        if first <= day <= last and observations.setdefault(key, value) != value:
            conflict = min(conflict, key) if conflict else key

    has_lots = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_holdings'").fetchone()
    for aid, version in journals:
        row = study_with_history(sources, version)
        market = row["market"]
        daily = json.loads(row["daily"])
        try:
            _verify_marks(row["payload"], daily, sorted(daily), market, observe)
            actions = json.loads(row["inputs"]).get("actions", {})
            for day, symbol, ratio in _split_observations(daily, actions, first, last):
                observe(market, symbol, day, ratio, "split")
            for day, ratios in shadow_splits[aid].items():
                if first < day <= last:
                    for symbol, ratio in ratios.items():
                        observe(market, symbol, day, ratio, "split")
        except (KeyError, TypeError, IndexError, AttributeError, zlib.error) as exc:
            raise ValueError("journal_evidence_unavailable") from exc
        if has_lots:
            for day, raw in db.execute(
                "SELECT date,marks FROM nav_holdings WHERE account_id=? AND date BETWEEN ? AND ?",
                (aid, first, last),
            ):
                for lot in json.loads(raw):
                    observe(market, lot["symbol"], day, Decimal(str(float(lot["close"]))))
    return conflict


def _opening_keys(db, aid, info):
    """Identify repeated snapshots and, for newer openings, repeated connected accounts."""
    requests = db.execute(
        "SELECT request_hash FROM requests WHERE kind='create' AND account_id=?", (aid,)
    ).fetchall()
    identity = _creation_identity(requests[0][0]) if len(requests) == 1 else None
    if not identity or identity[0] != info["source_id"] or not info["segments"]:
        raise ValueError("invalid_source_lineage")
    event = info["segments"][0]
    pin = identity[3] if len(identity) == 4 else None
    if isinstance(pin, str):
        pin = {"portfolio_digest": pin}
    if pin is None:
        pin = {}
    if (not isinstance(pin, dict) or not isinstance(event, dict)
            or not _valid_opening_pin(pin, event)
            or event.get("portfolio_digest") != pin.get("portfolio_digest")):
        raise ValueError("invalid_source_lineage")
    keys = set()
    for key in ("portfolio_digest", "account_pin", "broker_pin"):
        if key in pin:
            if not isinstance(pin[key], str) or not re.fullmatch("[a-f0-9]{64}", pin[key]):
                raise ValueError("invalid_source_lineage")
            keys.add((key, pin[key]))
    return keys


def combine(ledger, ids, base, now, deadline):
    """Consolidate distinct source accounts without transferring simulated cash.

    Args:
        ledger: Shared trading ledger.
        ids: Independently funded shadow accounts.
        base: Reporting currency.
        now: Observation cutoff.
        deadline: FX retrieval budget.

    Returns:
        Common dates, FX evidence and two time-weighted return curves.

    Raises:
        ValueError: Repeated source, missing account or incompatible series.
    """
    db = ledger.connection
    legs = []
    histories = []
    journal_credits = []
    accounts = []
    seen = set()
    seen_openings = set()
    journals = []
    shadow_splits = {}
    conflict = None
    with store(readonly=True) as sources, db:
        sources.execute("BEGIN")
        db.execute("BEGIN")
        for aid in ids:
            marks = {}
            history = {}
            journal_credits.append({})
            shadow_splits[aid] = {}
            info = compare(ledger, aid, sources=sources, marks=marks, gap_history=history,
                           split_marks=shadow_splits[aid], journal_credits=journal_credits[-1])
            histories.append(history)
            if not info:
                raise ValueError("shadow_account_required")
            # A corrected journal and its original represent the same assets.
            # A stopped account remains pinned even after later imports.
            journal = get_study(sources, info["source_id"], info["journal_version"])
            origin = source_origin(sources, journal)
            if origin in seen:
                raise ValueError("distinct_shadow_sources_required")
            seen.add(origin)
            openings = _opening_keys(db, aid, info)
            if seen_openings.intersection(openings):
                raise ValueError("distinct_shadow_sources_required")
            seen_openings.update(openings)
            journals.append((aid, info["journal_version"]))
            currency = ledger.account(aid)["base_currency"]
            legs.append((currency, marks))
            accounts.append(dict(
                account_id=aid, currency=currency, anchor=info["anchor"], through=info["through"],
                reason=info["reason"], stopped=info["stopped"],
                opening_basis=info["opening_basis"], activity_source=info["activity_source"],
                **({"evidence_break": info["evidence_break"]} if "evidence_break" in info else {}),
            ))
        common = sorted(set.intersection(*(set(m) for _, m in legs)))
        if len(common) > 1:
            conflict = _first_conflict(sources, db, journals, common[0], common[-1], shadow_splits=shadow_splits)
            if conflict:
                common = [day for day in common if day < conflict[0]]
    currencies = {c for c, _ in legs} | {base}
    if len(currencies) > 1 and len(common) > 1:
        start = datetime.fromisoformat(common[0]).replace(tzinfo=UTC) - timedelta(days=10)
        # No FX observation after the final common close can enter the report.
        last_close = datetime.fromisoformat(common[-1]).replace(tzinfo=UTC)
        load_rates(ledger, currencies, start, min(now, last_close), deadline)
    result = _aggregate(db, legs, base, common, currencies, histories=histories, accounts=accounts,
                        journal_credits=journal_credits)
    if conflict and result["reason"] in (None, "waiting_for_common_marks"):
        day, market, symbol, kind = conflict
        result.update(reason=f"journal_conflicting_{kind}", conflict=dict(date=day, market=market, symbol=symbol))
    result["accounts"] = accounts
    return result


def _gap_summary(groups):
    """Reconcile Shadow minus journal at shared closes, all in reporting currency."""
    terms = {key: sum(group["terms"][key] for group in groups) for key in _GAP_TERMS}
    matched = sum(group["matched_sides"] for group in groups)
    opening, fx, closing = (
        sum(group["paper"][key] - group["real"][key] for group in groups)
        for key in ("opening", "fx_effect", "closing")
    )
    return {
        **_coverage_summary({k: sum(group["coverage"][k] for group in groups) for k in _COVERAGE_TERMS}),
        **{key: float(amount) for key, amount in terms.items()},
        "matched_sides": matched,
        "price_effect": float(terms["price_effect"]) if matched else None,
        "opening_gap": float(opening),
        "fx_effect": float(fx),
        "unexplained": float(sum(group["unexplained"] for group in groups)),
        "gap": float(closing),
    }


def _aggregate(db, legs, base, common, currencies, *, histories=None, accounts=None, journal_credits=None):
    result = {
        "currency": base,
        "anchor": None,
        "through": None,
        "curve": [],
        "difference_pp": None,
        "reason": None,
    }
    flows = sorted({day for _, m in legs for day, mark in m.items() if mark[2]})
    previous = None
    prior_rates = {}
    returns = _PairedReturns()
    components = ("opening", "transfers", "local_pnl", "fx_effect", "closing")

    def new_group():
        group = {side: dict.fromkeys(components, Decimal(0)) for side in ("real", "paper")}
        if histories is not None:
            group["terms"] = dict.fromkeys(_GAP_TERMS, Decimal(0))
            group["matched_sides"] = 0
            group["unexplained"] = Decimal(0)
            group["coverage"] = dict.fromkeys(_COVERAGE_TERMS, Decimal(0))
        return group

    # Keep each sleeve separate until the last step. Opposite contributions
    # can cancel even within a single currency.
    translated = [new_group() for _ in legs]
    native = [new_group() if accounts is not None and ccy != base else None for ccy, _ in legs]
    by_currency = {}
    for (ccy, _), group in zip(legs, translated, strict=True):
        by_currency.setdefault(ccy, []).append(group)
    opening_day = None
    for day in common:
        instant = datetime.fromisoformat(day).replace(tzinfo=UTC)
        try:
            fxday, rates = (None, {base: Decimal(1)}) if len(currencies) == 1 else _rates(db, currencies, instant)
        except InvalidOperation:
            rates = None
        if not rates or any(not rate.is_finite() or rate <= 0 for rate in rates.values()):
            result["reason"] = "missing_fx"
            break
        values = [sum(m[day][i] * rates[base] / rates[c] for c, m in legs) for i in range(2)]
        if previous is None:
            result["anchor"] = day
            opening_day = fxday
        else:
            # Never bridge a non-common transfer date or compound across a broken interval.
            if any(previous < d < day for d in flows):
                result["reason"] = "unmatched_flow"
                break
            # Cancel withdrawals in native units before dividing by FX rates.
            # Separate conversions can leave a residual even with Decimal.
            capitals = [
                sum((m[previous][i] + m[day][2]) * prior_rates[base] / prior_rates[c] for c, m in legs)
                for i in range(2)
            ]
            credit = Decimal(0)
            if not capitals[0] and values[0] and journal_credits is not None:
                # An exchange may have settled the credit before the next
                # common close. Revalue only the verified journal cash.
                for (ccy, marks), credits in zip(legs, journal_credits, strict=True):
                    amount = sum((v for d, v in credits.items() if previous < d <= day), Decimal(0))
                    if amount != marks[day][0]:
                        credit = Decimal(0)
                        break
                    credit += amount * rates[base] / rates[ccy]
            point_returns = returns.append(day, capitals, values, journal_credit=credit)
            if point_returns is None:
                result["reason"] = "nonpositive_base"
                break
            result["curve"].append({"date": day, "fx_date": fxday, **point_returns})
            result.update(
                through=day,
                real_nav=float(values[0]),
                paper_nav=float(values[1]),
            )
        for index, (ccy, marks) in enumerate(legs):
            opening_rate = prior_rates[base] / prior_rates[ccy] if previous is not None else None
            closing_rate = rates[base] / rates[ccy]
            groups = [(translated[index], opening_rate, closing_rate)]
            if native[index] is not None:
                groups.append((native[index], Decimal(1), Decimal(1)))
            for group, old, new in groups:
                if previous is not None and histories is not None:
                    # Include intervening fills, excluding all pre-anchor activity.
                    start, end = histories[index][previous], histories[index][day]
                    group["matched_sides"] += end["matched_sides"] - start["matched_sides"]
                    for key in _COVERAGE_TERMS:
                        rate = 1 if key.endswith("_matches") else old
                        group["coverage"][key] += (end[key] - start[key]) * rate
                    # Reconcile in native units before rounding separate FX conversions.
                    change = (marks[day][1] - marks[day][0]) - (marks[previous][1] - marks[previous][0])
                    changes = {key: end[key] - start[key] for key in _GAP_TERMS}
                    group["unexplained"] += (change - sum(changes.values())) * old
                    for key, amount in changes.items():
                        group["terms"][key] += amount * old
                for i, side in enumerate(("real", "paper")):
                    row = group[side]
                    closing = marks[day][i]
                    row["closing"] = closing * new
                    if previous is None:
                        row["opening"] = row["closing"]
                        continue
                    transfer = marks[day][2]
                    row["transfers"] += transfer * old
                    row["local_pnl"] += (closing - marks[previous][i] - transfer) * old
                    row["fx_effect"] += closing * (new - old)
        previous, prior_rates = day, rates
    if result["curve"]:
        def totals(groups):
            summary = {
                side: {key: float(sum(group[side][key] for group in groups)) for key in components}
                for side in ("real", "paper")
            }
            if histories is not None:
                summary["equity_gap"] = _gap_summary(groups)
            return summary

        result["attribution"] = {
            "opening_fx_date": opening_day,
            **totals(translated),
            "by_currency": {ccy: totals(groups) for ccy, groups in by_currency.items()},
        }
        if accounts is not None:
            for account, group, local in zip(accounts, translated, native, strict=True):
                account["reporting"] = totals((group,))
                if local is not None:
                    account["native"] = totals((local,))
        returns.finish(result)
    elif not result["reason"]:
        result["reason"] = "waiting_for_common_marks"
    return result
