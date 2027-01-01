"""Read original basket orders and fills without copying or changing a ledger."""

from contextlib import closing
from datetime import datetime, timedelta
import sqlite3


def _records(pin):
    """Resolve an owned frozen basket and its complete read-only order evidence.

    Args:
        pin: Owning strategy and immutable basket revision.

    Returns:
        Configuration, checkpoints, panel frames, original orders, fills and
        verified source metadata. The original ledger is never opened for writes.
    """
    from src.projects.store import ProjectStore, idea_definition_sha256
    from src.projects.risk_rules import _basket_records
    from src.projects.basket import audit
    from src.paper.calendar import session
    from src.paper.ledger import timestamp

    with closing(ProjectStore()) as store:
        idea = store.get_idea(pin.idea)
        if not idea or idea.disabled_at or idea.kind != "strategy":
            raise ValueError("Select the basket's owning active strategy.")
        document, config, points, frames = _basket_records(
            store, idea, pin.revision, idea_definition_sha256(idea))
        checked = audit(store, idea, pin.revision)
        result = document["result"]
        path = store.project_dir(idea.project_id) / "simulation" / (result["key"] + ".db")
        end = session("us", config.through)
        exit_expected = None
        if config.exit_plan:
            from src.projects.basket_exit import load_plan
            from src.projects.panel import resolve

            _, complete = resolve(store, idea, config.panel)
            exit_expected = load_plan(store, idea, config, complete)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            orders = [dict(r) for r in db.execute(
                "SELECT * FROM orders WHERE account_id=? AND session_date<=? ORDER BY submitted_at,id",
                (result["account"], str(config.through)))]
            fills = [dict(r) for r in db.execute(
                "SELECT * FROM fills WHERE account_id=? AND fill_instant<=? ORDER BY fill_instant,id",
                (result["account"], timestamp(end.closes)))]
            from src.projects.basket_exit import retained_proof

            exit_proof = retained_proof(db, result["account"], exit_expected)
            if exit_proof != result.get("exit_plan"):
                raise ValueError("Restore the original exit-plan receipt bound before local execution.")
        if len(orders) > 500 or len(fills) > 500:
            raise ValueError("Choose a basket prefix with at most 500 original orders and fills.")
        order_ids = {r["id"]: r for r in orders}
        if len(order_ids) != len(orders) or len({r["id"] for r in fills}) != len(fills):
            raise ValueError("Restore the basket's distinct original order and fill identities.")
        for fill in fills:
            order = order_ids.get(fill["order_id"])
            day = fill["session_date"]
            clock = session("us", datetime.fromisoformat(day).date())
            if (not order or not clock or day not in points or order["session_date"] != day
                    or order["phase"] != "open" or datetime.fromisoformat(fill["fill_instant"]) != clock.opens
                    or fill["account_id"] != order["account_id"] or fill["qty"] <= 0):
                raise ValueError("Restore linked original basket orders and their verified opening fills.")
        dates = sorted(points)
        metadata = dict(basket=pin.model_dump(), project=idea.project_id,
                        traded_symbols=sorted({order_ids[f["order_id"]]["symbol"] for f in fills}),
                        account=result["account"], scope=result["scope"],
                        recorded_at=store.get_revision(pin.revision).created_at, ledger_key=result["key"],
                        version=result["version"], panel=config.panel, rules=[r.revision for r in config.rules],
                        start=dates[0], end=dates[-1], sessions=len(points), symbols=result["members"],
                        opening_cash_usd=config.cash,
                        closing_cash_usd=points[dates[-1]]["out"]["cash"],
                        closing_nav_usd=points[dates[-1]]["out"]["nav"],
                        audit={k: checked[k] for k in ("status", "sessions", "inventory", "cash", "nav", "fees",
                                                     "allocation", "external_fills", "internal_crosses",
                                                     "partial_fills", "gaps")},
                        original_orders=len(orders), original_fills=len(fills),
                        signal_basis="saved_frozen_decisions_not_independent_signal_rerun",
                        execution_basis="original_local_paper_open_orders_and_fills",
                        expected_fee_basis="saved_checkpoint_fee_not_independent_fee_forecast",
                        exit_basis="no_independently_defined_fixed_holding_exit_rule",
                        order_ids=[r["id"] for r in orders], fill_ids=[r["id"] for r in fills])
        if exit_proof:
            metadata.update(exit_plan=exit_proof, exit_basis="frozen_before_local_research_execution")
    return config, points, frames, orders, fills, metadata


def basket_execution(pin, *, reference=None, restart_from=None):
    """Compare saved net demand and opening prices with the original Paper tape.

    Signal and target records are shown once as recorded evidence. They are not
    declared matched against an independent strategy run. Internal transfers
    remain outside the external order and fill comparison.

    Args:
        pin: Owning strategy and immutable basket revision.

    Returns:
        Canonical comparison streams and their verified source metadata.
    """
    if reference:
        from .review_basket_compare import independent_execution

        return independent_execution(pin, reference, restart_from=restart_from)
    if restart_from:
        raise ValueError("Choose the independent same-version reference for a restart check.")
    from src.paper.calendar import session
    from .review_execution import Event, Replay, Stream

    config, points, frames, orders, fills, metadata = _records(pin)
    expected, actual = [], []
    by_day = {(r["session_date"], r["symbol"]): r for r in orders}
    if len(by_day) != len(orders):
        raise ValueError("Select a basket with one original net order per symbol and execution window.")
    ordered = sorted(points)
    decisions, last_targets = [], {}
    for index, day in enumerate(ordered):
        point = points[day]
        clock = session("us", datetime.fromisoformat(day).date())
        targets = point["out"]["target"]
        decisions.append(dict(day=day, at=clock.closes.isoformat(), inputs=point["inputs"],
                              signal=point["out"]["signal"], target=targets,
                              holdings=point["out"]["holdings"], cash=point["out"]["cash"],
                              nav=point["out"]["nav"]))
        for sleeve, weights in enumerate(targets):
            if last_targets.get(sleeve) == weights:
                continue
            last_targets[sleeve] = weights
            for symbol, weight in weights.items():
                actual.append(Event(key=day + ":" + config.rules[sleeve].revision + ":" + symbol,
                                    symbol=symbol, stage="target", at=clock.closes, weight=weight))
        for trade in point["out"]["fills"]:
            net = trade.get("net")
            if not net:
                continue
            symbol = trade["symbol"]
            key = day + ":" + symbol
            original = by_day.get((day, symbol))
            prior = session("us", datetime.fromisoformat(ordered[index - 1]).date()) if index else None
            order_id = original["id"] if original else None
            expected.append(Event(key=key, symbol=symbol, stage="order", order=order_id,
                                  at=prior.closes + timedelta(minutes=20) if prior else None,
                                  side="buy" if net > 0 else "sell", quantity=abs(net), status="filled"))
            expected.append(Event(key=key, symbol=symbol, stage="fill", order=order_id, at=clock.opens,
                                  side="buy" if net > 0 else "sell", quantity=abs(net),
                                  price=frames[day][symbol]["open"], fee=trade.get("fee"), status="filled"))
            decisions[-1].setdefault("orders", []).append(dict(
                symbol=symbol, decision_day=str(prior.day) if prior else None, order=order_id,
                requested=trade.get("requested"), net=net, filled=trade.get("filled"),
                reason=trade.get("reason"), allocation=trade.get("allocation")))
    for order in orders:
        actual.append(Event(key=order["session_date"] + ":" + order["symbol"], symbol=order["symbol"],
                            stage="order", order=order["id"], at=order["submitted_at"], side=order["side"],
                            quantity=order["qty"], status=order["status"]))
    lookup = {r["id"]: r for r in orders}
    for fill in fills:
        order = lookup[fill["order_id"]]
        actual.append(Event(key=fill["session_date"] + ":" + order["symbol"], symbol=order["symbol"],
                            stage="fill", order=order["id"], at=fill["fill_instant"], side=order["side"],
                            quantity=fill["qty"], price=float(fill["price"]), fee=float(fill["fee"]), status="filled"))
    shared = dict(version=metadata["version"], capital=config.cash, currency="USD", timezone="America/New_York")
    return Replay(expected=Stream(source="backtest", events=expected, **shared),
                  actual=Stream(source="paper", events=actual, **shared)), dict(metadata, decisions=decisions)


def basket_journal(pin, symbol):
    """Reuse original external fills and same-version OHLC for the FIFO journal.

    Args:
        pin: Owning strategy and immutable basket revision.
        symbol: Qualified listing with original external fills.

    Returns:
        Canonical journal fills, same-version daily bars and source metadata.
    """
    from .review_journal import Fill, Bar

    config, _, frames, orders, raw, metadata = _records(pin)
    if config.conversions:
        raise ValueError("This basket contains identity conversions; use its history-aware journal instead.")
    lookup = {r["id"]: r for r in orders}
    fills = [Fill(at=r["fill_instant"], side=lookup[r["order_id"]]["side"], quantity=r["qty"],
                  price=float(r["price"]), fee=float(r["fee"]), lot_id=r["id"])
             for r in raw if lookup[r["order_id"]]["symbol"] == symbol]
    bars = [Bar(day=day, **{k: values[symbol][k] for k in ("open", "high", "low", "close")})
            for day, values in sorted(frames.items()) if symbol in values]
    if not fills:
        raise ValueError("Choose a symbol with original external fills in this basket.")
    return fills, bars, dict(metadata, income_scope="price_path_excludes_dividend_cash", symbol=symbol)
