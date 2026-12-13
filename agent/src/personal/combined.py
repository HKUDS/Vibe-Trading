"""Aggregate independently settled shadow sleeves with observable FX."""

from datetime import datetime, timedelta, UTC
from decimal import Decimal
import json

from src.paper.fx import load_rates, _rates
from .comparison import compare, _risk
from .store import store, get_study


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
    seen = set()
    with store(readonly=True) as sources, db:
        sources.execute("BEGIN")
        db.execute("BEGIN")
        for aid in ids:
            marks = {}
            info = compare(ledger, aid, sources=sources, marks=marks)
            if not info:
                raise ValueError("shadow_account_required")
            # A corrected journal and its original represent the same assets.
            origin = info["source_id"]
            lineage = set()
            while True:
                if origin in lineage:
                    raise ValueError("invalid_source_lineage")
                lineage.add(origin)
                row = get_study(sources, origin)
                parent = json.loads(row["inputs"]).get("reconciled_from")
                if not parent:
                    break
                prior = sources.execute("SELECT source_id FROM studies WHERE version=?", (parent,)).fetchone()
                if not prior or prior[0] in seen:
                    raise ValueError("distinct_shadow_sources_required")
                origin = prior[0]
            if origin in seen:
                raise ValueError("distinct_shadow_sources_required")
            seen.add(origin)
            legs.append((ledger.account(aid)["base_currency"], marks))
    common = sorted(set.intersection(*(set(m) for _, m in legs)))
    currencies = {c for c, _ in legs} | {base}
    if len(currencies) > 1 and len(common) > 1:
        start = datetime.fromisoformat(common[0]).replace(tzinfo=UTC) - timedelta(days=10)
        load_rates(ledger, currencies, start, now, deadline)
    return _aggregate(db, legs, base, common, currencies)


def _aggregate(db, legs, base, common, currencies):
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
    prior, prior_rates = [], {}
    real = paper = Decimal(1)
    for day in common:
        instant = datetime.fromisoformat(day).replace(tzinfo=UTC)
        fxday, rates = (None, {base: Decimal(1)}) if len(currencies) == 1 else _rates(db, currencies, instant)
        if not rates:
            result["reason"] = "missing_fx"
            break
        values = [sum(m[day][i] * rates[base] / rates[c] for c, m in legs) for i in range(2)]
        if previous is None:
            result["anchor"] = day
        else:
            # Never bridge a non-common transfer date or compound across a broken interval.
            if any(previous < d < day for d in flows):
                result["reason"] = "unmatched_flow"
                break
            flow = sum(m[day][2] * prior_rates[base] / prior_rates[c] for c, m in legs)
            if min(prior) + flow <= 0:
                result["reason"] = "nonpositive_base"
                break
            real *= values[0] / (prior[0] + flow)
            paper *= values[1] / (prior[1] + flow)
            result["curve"].append(
                {"date": day, "fx_date": fxday, "real": float(real - 1), "paper": float(paper - 1)}
            )
            result.update(
                through=day,
                difference_pp=float(100 * (paper - real)),
                real_nav=float(values[0]),
                paper_nav=float(values[1]),
            )
        previous, prior, prior_rates = day, values, rates
    if result["curve"]:
        result["risk"] = {k: _risk(result["curve"], k) for k in ("real", "paper")}
    elif not result["reason"]:
        result["reason"] = "waiting_for_common_marks"
    return result
