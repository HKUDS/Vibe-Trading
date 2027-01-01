"""One recorded basket decision and independent, explicitly retrospective scenarios."""

from datetime import date, timedelta

from src.paper.calendar import next_session
from src.paper.fees import decimal, money
from .basket import replay
from .divergence import differences
from .risk_rules import _basket_records
from .store import idea_definition_sha256
from .trained import digest


def _book_values(value):
    """Match monetary observations at the original USD ledger's cent precision."""
    if isinstance(value, list):
        return [_book_values(v) for v in value]
    if isinstance(value, dict):
        money_fields = {"nav", "cash", "fee", "flow", "fees", "pnl", "dividend", "unsettled", "protectedCash"}
        return {k: money(decimal(v)) if k in money_fields and isinstance(v, (int, float)) else _book_values(v)
                for k, v in value.items()}
    return value


def _trace(rows):
    """Adapt verified basket checkpoints to the existing first-divergence comparison."""
    return {
        day: dict(inputs=r["inputs"], signal=r["signal"], target=r["target"],
                  limits=[s["blocked"] for s in r["sleeves"]], fills=r["fills"],
                  fee=float(money(decimal(r["fee"]))), cash=float(money(decimal(r["cash"]))),
                  nav=float(money(decimal(r["nav"]))))
        for day, r in rows.items()
    }


def explain(store, idea, request):
    """Reuse the basket engine, with the original ledger opened only for verified reads.

    Args:
        store: Store belonging to the selected project.
        idea: Strategy owning the basket and its rule versions.
        request: Validated decision inputs, including an explicit hypothetical target.

    Returns:
        Source bindings, a matched control, independent daily paths and a reconciled
        decomposition. This is a retrospective local scenario, never forward evidence.
    """
    if (request.review or request.panel or request.outcome != "unknown" or request.evidence
            or request.fills or request.target is None or not request.source.strip()):
        raise ValueError("choose basket, target and a source explaining the retrospective hypothesis; omit other execution inputs")
    definition = idea_definition_sha256(idea)
    document, config, checkpoints, frames = _basket_records(store, idea, request.basket, definition)
    original = document["result"]
    end = request.through or original["through"]
    if end != original["through"]:
        raise ValueError("select a basket revision ending at the requested cutoff; do not extend or shorten its frozen window")
    choices = []
    for day, point in sorted(checkpoints.items()):
        if request.day and day != request.day:
            continue
        targets = point["out"]["target"]
        symbols = sorted(set().union(*(set(r) for r in targets)))
        for symbol in symbols:
            count = sum(r.get(symbol, 0) > 0 for r in targets)
            if (request.symbol is None or request.symbol == symbol) and count >= (1 if request.day else 2):
                choices.append((day, symbol))
    if not choices:
        raise ValueError("select an observed recommendation; without a day, choose a stock recommended by two sleeves")
    day, symbol = choices[0]
    selected = checkpoints[day]["out"]
    nav = decimal(selected["nav"])
    amounts = [decimal(s["nav"]) * decimal(s["target"].get(symbol, 0)) for s in selected["sleeves"]]
    total = sum(amounts, decimal(0))
    if total <= 0 or nav <= 0:
        raise ValueError("select an observed positive recommendation")
    weight = float(total / nav)
    weights = [float(decimal(request.target) * nav * v / total / decimal(s["nav"]))
               for v, s in zip(amounts, selected["sleeves"], strict=True)]
    if request.target == weight:
        weights = [s["target"].get(symbol, 0) for s in selected["sleeves"]]
    if any(sum(s["target"].values()) - s["target"].get(symbol, 0) + w > 1 + 1e-9
           for s, w in zip(selected["sleeves"], weights, strict=True)):
        raise ValueError("manual target exceeds a funded sleeve budget; lower the target or review a new allocation")
    entry = next_session("us", date.fromisoformat(day) + timedelta(days=1))
    bindings = dict(basis=request.basket, day=day, symbol=symbol, weights=weights)
    base = config.model_dump(mode="json")
    base.update(previous="", compare="")
    source_rows = {stamp: point["out"] for stamp, point in checkpoints.items()}
    paths = {}
    results = {}
    for name, kind in (("original", "control"), ("manual", "manual"), ("hold", "hold")):
        result = replay(store, idea, base, _scenario=dict(bindings, kind=kind))
        wrapped = dict(input=base, result=result)
        _, _, points, _ = _basket_records(store, idea, None, definition, document=wrapped)
        paths[name] = {stamp: point["out"] for stamp, point in points.items()}
        results[name] = result
    if _book_values(paths["original"]) != _book_values(source_rows):
        raise ValueError("control replay differs from the frozen source; inspect runtime, costs and original ledger before attribution")
    for name in ("manual", "hold"):
        if any(_book_values(paths[name][stamp]) != _book_values(source_rows[stamp]) for stamp in source_rows if stamp < day):
            raise ValueError("counterfactual changed state before the selected decision")
    first = differences(_trace(paths["original"]), _trace(paths["manual"]), day, end, original["version"])["first"]
    future = [stamp for stamp in source_rows if stamp > day]
    gaps = ["manual_target_posthoc", "simulation_not_broker_execution"]
    if not config.dividends and not config.conversions:
        gaps.append("source_has_no_corporate_action_evidence")
    attribution = None
    summaries = []
    daily = []
    entry_row = frames.get(str(entry.day), {}).get(symbol)
    final_row = frames.get(end, {}).get(symbol)
    if not entry_row or not final_row or not future:
        gaps.append("price_window_pending")
    else:
        price = decimal(entry_row["open"])
        mark = decimal(final_row["close"])

        def components(rows):
            quantity = timing = execution = fees = decimal(0)
            for stamp in future:
                bar = frames.get(stamp, {}).get(symbol)
                for fill in rows[stamp]["fills"]:
                    if fill["symbol"] != symbol or not fill.get("filled"):
                        continue
                    if not bar:
                        raise ValueError("missing execution-day open; keep attribution unknown")
                    q = decimal(fill["filled"])
                    quantity += q
                    timing += q * (price - decimal(bar["open"]))
                    execution += q * (decimal(bar["open"]) - decimal(fill["price"]))
                    fees += decimal(fill["fee"])
            return quantity, timing, execution, fees

        left, right = components(paths["original"]), components(paths["manual"])
        sizing = (right[0] - left[0]) * (mark - price)
        timing, execution, fees = right[1] - left[1], right[2] - left[2], left[3] - right[3]
        effect = decimal(paths["manual"][end]["nav"]) - decimal(source_rows[end]["nav"])
        residual = effect - sizing - timing - execution - fees
        attribution = dict(environment="paper", scope="manual_minus_control_portfolio",
                           currency="USD", baseline="first_next_session_open",
                           sizing=float(sizing), timing=float(timing), execution=float(execution), fee=float(fees),
                           residual=float(residual), net=float(effect), entry_price=float(price), exit_price=float(mark),
                           reason="residual includes other holdings, corporate cash and cent rounding")
        if abs(residual) > decimal("0.005"):
            gaps.append("other_effects_unseparated")
    for name, rows in paths.items():
        flow = sum((decimal(rows[stamp]["flow"]) for stamp in future), decimal(0))
        fee = sum((decimal(rows[stamp]["fee"]) for stamp in future), decimal(0))
        final = rows[end]
        summaries.append(dict(plan=name, account=results[name]["account"],
                              weight=weight if name == "original" else request.target if name == "manual" else None,
                              quantity=final["holdings"].get(symbol, 0) - selected["holdings"].get(symbol, 0),
                              fee=float(fee), net=float(decimal(final["nav"]) - nav - flow),
                              nav=final["nav"], cash=final["cash"]))
        points = []
        for stamp, row in rows.items():
            if stamp < day:
                continue
            points.append(dict(day=stamp, cash=row["cash"], nav=row["nav"], fee=row["fee"], flow=row["flow"],
                               holdings=row["holdings"], target=row["target"], signal=row["signal"],
                               proposed=sum(s["nav"] * s["target"].get(symbol, 0) for s in row["sleeves"]) / row["nav"],
                               fills=[f for f in row["fills"] if f["symbol"] == symbol],
                               limits=[s["blocked"] for s in row["sleeves"]], unsettled=row["unsettled"],
                               protectedCash=row["protectedCash"], gaps=row["gaps"]))
        daily.append(dict(plan=name, account=results[name]["account"], count=len(rows), rows=points))
    feasible = None
    if str(entry.day) in paths["manual"]:
        opening = paths["manual"][str(entry.day)]
        trades = [f for f in opening["fills"] if f["symbol"] == symbol]
        feasible = dict(scope="basket_execution_constraints", day=str(entry.day),
                        target=request.target, holdings=opening["holdings"].get(symbol, 0),
                        cash=opening["cash"], fills=trades,
                        limits=[s["blocked"].get(symbol) for s in opening["sleeves"]],
                        protectedCash=opening["protectedCash"], unsettled=opening["unsettled"])
    return dict(status="pending" if "price_window_pending" in gaps else "simulated",
                scope="counterfactual_replay", basket=request.basket, source=request.source,
                panel=config.panel, rule=[s.revision for s in config.rules], sources=original.get("sources", []),
                version=original["version"], scenario_version=digest(bindings),
                symbol=symbol, day=day, through=end, original=weight, target=request.target,
                current=float(decimal(selected["holdings"].get(symbol, 0)) * decimal(checkpoints[day]["marks"][symbol]) / nav),
                basis=dict(account=original["account"], version=original["version"], scope=original["scope"],
                           currency="USD", unit="fraction_of_total_nav", through=end,
                           fee_basis="original_engine_schedule_not_broker_receipts",
                           manual_policy="fixed_sleeve_weights_from_decision", hold_policy="no_trade_in_selected_stock"),
                control=dict(status="matched", count=len(source_rows), account=results["original"]["account"], precision="USD ledger cents"),
                first=first, rows=summaries, paths=daily, feasible=feasible, attribution=attribution, gaps=gaps)
