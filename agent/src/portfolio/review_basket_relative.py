"""Read-only attribution against the saved, verified local basket ledger."""

from contextlib import closing
from dataclasses import asdict
from datetime import date
from math import prod

from .review_market import Evidence, Text, Price


class BasketPin(Evidence):
    idea: Text
    revision: Text


class BenchmarkClose(Evidence):
    day: date
    close: Price


def basket_relative(case):
    """Link holding effects and an explicit ledger residual to actual basket TWR.

    The holding view keeps each previous close's positions unchanged. Actual
    open trades, costs, corporate events and currency changes can differ from
    that view. Their combined residual is never relabelled stock selection.
    """
    from src.projects.store import ProjectStore, idea_definition_sha256
    from src.projects.risk_rules import _basket_records
    from src.quantlib.attribution import brinson_fachler, carino_factor
    from src.projects.basket import audit

    if case.currency != "USD" or any((case.periods, case.versions, case.version, case.binding, case.report, case.factors)):
        raise ValueError("Select one USD basket and benchmark closes; leave other attribution sources and factors empty.")
    if not case.benchmark.endswith(".US"):
        raise ValueError("Select the benchmark by its qualified US listing, for example SPY.US.")
    benchmark = {str(v.day): v.close for v in case.benchmark_closes}
    if len(benchmark) != len(case.benchmark_closes):
        raise ValueError("Supply distinct benchmark closing dates for the complete basket window.")
    with closing(ProjectStore()) as store:
        idea = store.get_idea(case.basket.idea)
        if not idea or idea.disabled_at or idea.kind != "strategy":
            raise ValueError("Select the basket's owning active strategy.")
        document, config, checkpoints, _ = _basket_records(
            store, idea, case.basket.revision, idea_definition_sha256(idea))
        checked = audit(store, idea, case.basket.revision)
    ordered = sorted(checkpoints.items())
    if len(ordered) < 2:
        raise ValueError("Attribution needs at least two saved closing checkpoints.")
    dates = [day for day, _ in ordered]
    if not benchmark:
        return dict(scope="basket", status="needs_benchmark", start=dates[0], end=dates[-1],
                    currency="USD", benchmark=case.benchmark, checkpoints=len(ordered), periods=len(ordered) - 1,
                    basket=case.basket.model_dump(), account=document["result"]["account"],
                    version=document["result"]["version"], panel=config.panel, rules=[v.revision for v in config.rules],
                    source=case.source, uncovered=checked["gaps"],
                    next="fetch_complete_daily_benchmark_for_saved_close_window")
    if any(day not in benchmark for day in dates):
        raise ValueError("Fetch the benchmark on every saved basket close, including the opening close.")
    rows = []
    for (previous_day, before), (day, point) in zip(ordered, ordered[1:]):
        original, current = before["out"], point["out"]
        base = original["nav"] + current["flow"]
        if base <= 0 or current["nav"] <= 0:
            raise ValueError("A positive funded account NAV is required for basket attribution.")
        holdings = original["holdings"]
        missing = [k for k, q in holdings.items() if q and
                   (k not in before["marks"] or k not in point["marks"] or float(before["marks"][k]) <= 0)]
        if missing:
            raise ValueError("Missing held-asset marks in the verified basket window.")
        weights = {k: q * float(before["marks"][k]) / base for k, q in holdings.items() if q}
        weights["CASH_AND_RIGHTS"] = 1 - sum(weights.values())
        if weights["CASH_AND_RIGHTS"] < -1e-9:
            raise ValueError("The saved basket opening assets exceed funded NAV.")
        weights.setdefault(case.benchmark, 0)
        returns = {k: float(point["marks"][k]) / float(before["marks"][k]) - 1 for k in holdings if holdings[k]}
        rb = benchmark[day] / benchmark[previous_day] - 1
        returns.setdefault(case.benchmark, rb)
        returns["CASH_AND_RIGHTS"] = 0.0
        target = {k: float(k == case.benchmark) for k in weights}
        holding = brinson_fachler(weights, target, returns, {**returns, case.benchmark: rb})
        actual = current["nav"] / base - 1
        rows.append(dict(start=previous_day, end=day, portfolio_return=actual,
                         benchmark_return=rb, holding_return=holding.portfolio_return,
                         allocation=holding.allocation, selection=holding.selection,
                         interaction=holding.interaction, ledger_residual=actual - holding.portfolio_return,
                         fees_usd=current["fee"], flow_usd=current["flow"],
                         nav_usd=current["nav"], sectors=[asdict(v) for v in holding.sectors]))
    actual_total = prod(1 + r["portfolio_return"] for r in rows) - 1
    benchmark_total = prod(1 + r["benchmark_return"] for r in rows) - 1
    factor = carino_factor(actual_total, benchmark_total)
    for r in rows:
        r["link_scale"] = carino_factor(r["portfolio_return"], r["benchmark_return"]) / factor
    components = {key: sum(r[key] * r["link_scale"] for r in rows)
                  for key in ("allocation", "selection", "interaction", "ledger_residual")}
    groups = sorted({s["sector"] for r in rows for s in r["sectors"]})
    sectors = []
    for group in groups:
        effect = {key: sum(s[key] * r["link_scale"] for r in rows for s in r["sectors"] if s["sector"] == group)
                  for key in ("allocation", "selection", "interaction")}
        sectors.append(dict(sector=group, **effect, total=sum(effect.values())))
    if abs(sum(components.values()) - (actual_total - benchmark_total)) > 1e-8:
        raise ValueError("Basket attribution did not reconcile to the original NAV series.")
    from .review_basket_views import peer_view, realized_view

    views = {}
    if case.sector_tags:
        views["peer_view"] = peer_view(case.sector_tags, ordered, rows, actual_total - benchmark_total)
    if case.spreads or case.market_model:
        views["realized_view"] = realized_view(case, rows, actual_total - benchmark_total)
    return dict(**views, scope="basket", simulation_scope=document["result"]["scope"],
                source=case.source, benchmark_source=case.benchmark_source,
                start=dates[0], end=dates[-1], currency="USD", benchmark=case.benchmark,
                basket=case.basket.model_dump(), project=idea.project_id,
                account=document["result"]["account"], version=document["result"]["version"],
                panel=config.panel, rules=[r.revision for r in config.rules],
                portfolio_return=actual_total, benchmark_return=benchmark_total,
                active_return=actual_total - benchmark_total, **components,
                method="previous_close_holdings_with_linked_actual_ledger_residual",
                opening_nav_usd=ordered[0][1]["out"]["nav"], closing_nav_usd=ordered[-1][1]["out"]["nav"],
                fees_usd=sum(r["fees_usd"] for r in rows), sectors=sectors, rows=rows,
                periods=len(rows), checkpoints=len(ordered),
                uncovered=list(dict.fromkeys([*case.uncovered, *checked["gaps"],
                    "residual_includes_trading_costs_income_and_unexplained_timing",
                    *(["not_sector_or_factor_attribution"] if not views else
                      ["benchmark_constituents_not_looked_through"])])))


def from_market(inputs, run_dir, roots):
    """Resolve the current captured benchmark series through the existing reader."""
    from src.projects.market_input import market_payload

    data = dict(inputs)
    ref = data.pop("market_result")
    if data.pop("benchmark_closes", None) not in (None, []):
        raise ValueError("Use market_result alone, without manually supplied benchmark_closes.")
    # Provenance is derived from the verified receipt, never the optional label.
    data.pop("benchmark_source", None)
    symbol = data.get("benchmark")
    result = market_payload(ref, run_dir, roots)
    meta = result.get("_provenance", {}).get(symbol, {})
    rows = result.get(symbol)
    if isinstance(rows, dict) and rows.get("truncated") is False:
        rows = rows.get("data")
    if (not data.get("basket") or not isinstance(rows, list) or not rows
            or meta.get("timestamp_basis") != "session_date" or not meta.get("source")
            or not meta.get("adjustment") or meta.get("quote_currency") != data.get("currency")):
        raise ValueError("Fetch a complete daily benchmark with currency, adjustment and provenance for this basket.")
    from datetime import datetime, time

    if any(not isinstance(r, dict) or not isinstance(r.get("trade_date"), str) or "close" not in r for r in rows):
        raise ValueError("Each captured benchmark bar needs its session date and closing price.")
    try:
        stamps = [datetime.fromisoformat(r["trade_date"]) for r in rows]
    except ValueError as exc:
        raise ValueError("Expected ISO benchmark session dates.") from exc
    days = [s.date() for s in stamps]
    if any(s.time() != time.min for s in stamps) or days != sorted(set(days)):
        raise ValueError("Use one complete benchmark bar per ordered exchange session date.")
    data["benchmark_closes"] = [dict(day=str(stamp.date()), close=r["close"]) for stamp, r in zip(stamps, rows)]
    data["benchmark_source"] = f'{meta["source"]}:{meta["adjustment"]}:{ref}'
    return data
