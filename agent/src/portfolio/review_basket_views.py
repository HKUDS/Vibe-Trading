"""Independent sector and realized active-risk views for a verified Paper basket."""

from datetime import date
from math import isclose, prod

from pydantic import Field

from .review_market import Evidence, Price, Text


class SectorTag(Evidence):
    symbol: Text
    sector: Text
    as_of: date
    source: Text


class SpreadClose(Evidence):
    day: date
    long_close: Price
    short_close: Price


class Spread(Evidence):
    name: Text
    source: Text
    long_symbol: Text
    short_symbol: Text
    quotes: list[SpreadClose] = Field(min_length=2, max_length=500)


def peer_view(tags, ordered, rows, active):
    """Use an explicit daily equal-weight peer benchmark, with a bridge to the selected benchmark."""
    from collections import defaultdict
    from src.quantlib.attribution import brinson_fachler

    labels = {t.symbol: t.sector for t in tags}
    if len(tags) != len(labels) or any(str(t.as_of) > ordered[0][0] for t in tags):
        raise ValueError("Use one dated sector per peer, known by the opening close.")
    if "CASH_AND_RIGHTS" in labels.values():
        raise ValueError("CASH_AND_RIGHTS is reserved for verified cash and receivables.")
    groups = defaultdict(list)
    for symbol, sector in labels.items():
        groups[sector].append(symbol)
    effects = {k: dict(allocation=0., selection=0., interaction=0.) for k in [*groups, "CASH_AND_RIGHTS"]}
    bridge = residual = 0.
    for r, (_, before), (_, after) in zip(rows, ordered, ordered[1:]):
        book = before["out"]["holdings"]
        base = before["out"]["nav"] + r["flow_usd"]
        if any(q and s not in labels for s, q in book.items()):
            raise ValueError("Supply dated sector evidence for every held security.")
        weights, returns = {}, {}
        for s in labels:
            start = float(before["marks"].get(s) or 0)
            end = float(after["marks"].get(s) or 0)
            if not start > 0 or not end > 0:
                raise ValueError("Each selected peer needs both verified closes in every interval.")
            weights[s] = book.get(s, 0) * start / base
            returns[s] = end / start - 1
        actual, reference, rp, rb = {}, {}, {}, {}
        for k, names in groups.items():
            actual[k] = sum(weights[s] for s in names)
            reference[k] = len(names) / len(labels)
            rb[k] = sum(returns[s] for s in names) / len(names)
            if actual[k]:
                rp[k] = sum(weights[s] * returns[s] for s in names) / actual[k]
        actual["CASH_AND_RIGHTS"] = 1 - sum(actual.values())
        rp["CASH_AND_RIGHTS"] = 0.
        part = brinson_fachler(actual, reference, rp, rb)
        scale = r["link_scale"]
        for sector in part.sectors:
            for key in effects[sector.sector]:
                effects[sector.sector][key] += getattr(sector, key) * scale
        bridge += (part.benchmark_return - r["benchmark_return"]) * scale
        residual += r["ledger_residual"] * scale
        r["peer_return"] = part.benchmark_return
    totals = {key: sum(x[key] for x in effects.values()) for key in ("allocation", "selection", "interaction")}
    if not isclose(sum(totals.values()) + bridge + residual, active, abs_tol=1e-8):
        raise ValueError("The peer decomposition does not reconcile to the verified ledger.")
    return dict(method="daily_equal_weight_selected_peers", benchmark_gap=bridge,
                gap_basis="Carino-linked contribution, not standalone peer return minus benchmark",
                peer_return=prod(1 + r["peer_return"] for r in rows) - 1,
                ledger_residual=residual, active_return=active, **totals,
                sectors=[dict(sector=k, **v) for k, v in effects.items()],
                classifications=[t.model_dump(mode="json") for t in tags])


def realized_view(case, rows, active):
    """Fit daily active returns in-sample and link contributions to the realized active return."""
    import numpy as np
    import pandas as pd
    from src.quantlib.factormodel import factor_return_attribution, factor_risk_decomposition

    days = [rows[0]["start"], *[r["end"] for r in rows]]
    series = {"benchmark": [r["benchmark_return"] for r in rows]}
    known = {case.benchmark: {str(q.day): q.close for q in case.benchmark_closes}}
    for style in case.spreads:
        if (style.name in {*series, "total", "specific", "unmatched_weight"}
                or style.long_symbol == style.short_symbol
                or not all(s.endswith(".US") for s in (style.long_symbol, style.short_symbol))
                or [str(q.day) for q in style.quotes] != days):
            raise ValueError("Select unique USD spreads and ordered closes matching every basket date.")
        for symbol, side in [(style.long_symbol, "long_close"), (style.short_symbol, "short_close")]:
            prices = {str(q.day): getattr(q, side) for q in style.quotes}
            prior = known.setdefault(symbol, prices)
            if any(prior[day] != prices[day] for day in days):
                raise ValueError("Use the same benchmark closes and identical prices for shared factor legs.")
        series[style.name] = [
            b.long_close / a.long_close - b.short_close / a.short_close
            for a, b in zip(style.quotes, style.quotes[1:])
        ]
    x = pd.DataFrame(series)
    y = np.array([r["portfolio_return"] - r["benchmark_return"] for r in rows])
    design = np.column_stack([np.ones(len(y)), x.values])
    if len(y) <= design.shape[1] or np.linalg.matrix_rank(design) != design.shape[1]:
        raise ValueError("More independent daily observations are required for realized factor attribution.")
    coef = np.linalg.lstsq(design, y, rcond=None)[0]
    residual = y - design @ coef
    risk = factor_risk_decomposition({"active": 1.}, pd.DataFrame([coef[1:]], index=["active"], columns=x.columns),
                                     x.cov(), {"active": float(np.var(residual, ddof=1))})
    if not isclose(risk.total_variance, float(np.var(y, ddof=1)), abs_tol=1e-12):
        raise ValueError("Factor covariance does not reconcile to observed daily active variance.")
    weighted = x.mul([r["link_scale"] for r in rows], axis=0).sum()
    pnl = factor_return_attribution(risk.portfolio_exposures, weighted, active)
    return dict(method="historical_active_ols", periods=len(rows), daily_intercept=float(coef[0]),
                realized_daily_risk=risk.total_volatility, specific=pnl["specific"],
                specific_share=risk.specific_variance_fraction, active_return=active,
                factors=[dict(factor=k, beta=float(risk.portfolio_exposures[k]), effect=float(pnl[k]),
                              variance_share=float(risk.factor_pcr[k])) for k in x],
                spreads=[s.model_dump(exclude={"quotes"}) for s in case.spreads])
