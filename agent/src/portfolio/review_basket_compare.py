"""Independent same-version basket traces and local restart reconciliation."""

from datetime import datetime
import json

from .review_basket_execution import _records
from .review_execution import Event, Replay, Restart, Stream


def _terms(config):
    return config.model_dump(mode="json", exclude={"through", "previous", "compare"})


def _streams(config, points, frames, orders, fills, *, requested):
    """Use real client IDs to correlate independently generated local orders."""
    from src.paper.calendar import session
    from src.paper.fees import calculate, decimal

    events, mapping = [], []
    by_day = {(r["session_date"], r["symbol"]): r for r in orders}
    if len(by_day) != len(orders):
        raise ValueError("Require one original net order per symbol and local execution window.")
    universe = sorted({symbol for rows in frames.values() for symbol in rows})
    last_signal = last_target = None
    for day, point in sorted(points.items()):
        row = point["out"]
        clock = session("us", datetime.fromisoformat(day).date())
        signals, targets = row["signal"], row["target"]
        for stage, values, prior in (("signal", signals, last_signal), ("target", targets, last_target)):
            if prior == values:
                continue
            for index, weights in enumerate(values):
                gaps = row["sleeves"][index]["gaps"]
                for symbol in universe:
                    unknown = symbol in gaps or "pause" in gaps.values()
                    value = weights.get(symbol, 0)
                    events.append(Event(key=day + ":" + config.rules[index].revision + ":" + symbol,
                                        symbol=symbol, stage=stage, at=clock.closes,
                                        **({"signal": None if unknown else value > 0} if stage == "signal"
                                           else {"weight": None if unknown else value})))
        last_signal, last_target = signals, targets
        if not requested:
            continue
        for trade in row["fills"]:
            net = trade.get("net")
            if not net:
                continue
            symbol = trade["symbol"]
            order = by_day.get((day, symbol))
            correlation = order["client_order_id"] if order else None
            fee = None
            if order:
                fee = float(calculate(json.loads(order["fee_params"]), "us", clock.day,
                                      "buy" if net > 0 else "sell", abs(net),
                                      decimal(frames[day][symbol]["open"])).total)
            events.append(Event(key=day + ":" + symbol, symbol=symbol, stage="order", order=correlation,
                                at=order["submitted_at"] if order else None,
                                side="buy" if net > 0 else "sell", quantity=abs(net), status="filled"))
            events.append(Event(key=day + ":" + symbol, symbol=symbol, stage="fill", order=correlation,
                                at=clock.opens, side="buy" if net > 0 else "sell", quantity=abs(net),
                                price=frames[day][symbol]["open"], fee=fee, status="filled"))
    if not requested:
        lookup = {r["id"]: r for r in orders}
        for order in orders:
            events.append(Event(key=order["session_date"] + ":" + order["symbol"], symbol=order["symbol"],
                                stage="order", order=order["client_order_id"], at=order["submitted_at"],
                                side=order["side"], quantity=order["qty"], status=order["status"]))
        for fill in fills:
            order = lookup[fill["order_id"]]
            events.append(Event(key=fill["session_date"] + ":" + order["symbol"], symbol=order["symbol"],
                                stage="fill", order=order["client_order_id"], at=fill["fill_instant"],
                                side=order["side"], quantity=fill["qty"], price=float(fill["price"]),
                                fee=float(fill["fee"]), status="filled"))
    for order in orders:
        mapping.append(dict(day=order["session_date"], symbol=order["symbol"],
                            client_order_id=order["client_order_id"], order_id=order["id"],
                            fill_ids=[r["id"] for r in fills if r["order_id"] == order["id"]]))
    return events, mapping


def independent_execution(pin, reference, *, restart_from=None):
    """Compare independent frozen decisions, then requested versus admitted size.

    Args:
        pin: Continued local Paper basket.
        reference: Same-version historical basket on a distinct local ledger.
        restart_from: Prior revision of the continued local Paper basket.

    Returns:
        Canonical execution streams, with full-window independent checks and
        optional restart proof. No ledger is created or changed here.
    """
    from src.projects.basket_decision import _trace, _book_values
    from src.projects.divergence import differences

    if pin.idea != reference.idea or pin.revision == reference.revision:
        raise ValueError("Select distinct independent baskets in the same owning strategy.")
    config, points, frames, orders, fills, metadata = _records(pin)
    base, previous, _, base_orders, base_fills, proof = _records(reference)
    if (metadata["scope"] != "paper_replay" or proof["scope"] != "historical_replay"
            or metadata["account"] == proof["account"] or metadata["ledger_key"] == proof["ledger_key"]
            or metadata["version"] != proof["version"] or _terms(config) != _terms(base)
            or sorted(points) != sorted(previous)):
        raise ValueError("Keep the same frozen rules, data, cash, costs and complete window on independent historical/Paper ledgers.")
    if config.compare != reference.revision:
        from .review_basket_relative import BasketPin

        bound, bound_points, _, _, _, bound_proof = _records(BasketPin(idea=pin.idea, revision=config.compare))
        if (bound_proof["scope"] != "historical_replay" or bound_proof["account"] != proof["account"]
                or bound_proof["ledger_key"] != proof["ledger_key"] or _terms(bound) != _terms(base)
                or any(day not in previous or _book_values(value["out"]) != _book_values(previous[day]["out"])
                       for day, value in bound_points.items())):
            raise ValueError("Select the historical revision bound to Paper, or its unchanged complete continuation.")
    a = _book_values({day: value["out"] for day, value in previous.items()})
    b = _book_values({day: value["out"] for day, value in points.items()})
    trace_a = json.loads(json.dumps(_trace(a), default=str))
    trace_b = json.loads(json.dumps(_trace(b), default=str))
    compared = differences(trace_a, trace_b, metadata["start"], metadata["end"], metadata["version"])
    expected, expected_ids = _streams(base, previous, frames, base_orders, base_fills, requested=True)
    actual, actual_ids = _streams(config, points, frames, orders, fills, requested=False)
    shared = dict(version=metadata["version"], capital=config.cash, currency="USD", timezone="America/New_York")
    restart = None
    restart_proof = None
    if restart_from:
        if restart_from.idea != pin.idea:
            raise ValueError("Select a restart prefix in the same owning strategy.")
        old, checkpoints, _, old_orders, old_fills, saved = _records(restart_from)
        if (config.previous != restart_from.revision or _terms(old) != _terms(config)
                or saved["account"] != metadata["account"] or saved["ledger_key"] != metadata["ledger_key"]
                or saved["scope"] != "paper_replay" or saved["start"] != metadata["start"]
                or saved["end"] >= metadata["end"] or saved["recorded_at"] >= metadata["recorded_at"]
                or any(_book_values(v["out"]) != _book_values(points[day]["out"]) for day, v in checkpoints.items())
                or any(r["status"] != "filled" for r in old_orders)):
            raise ValueError("Restore the actual saved prefix before its unchanged continued replay; open/unknown orders need separate reconciliation.")
        before = checkpoints[saved["end"]]["out"]
        after = points[saved["end"]]["out"]
        restart = Restart(account=saved["account"], observed_account=metadata["account"], environment="paper",
                          observed_environment="paper", recorded_at=saved["recorded_at"],
                          observed_at=metadata["recorded_at"], recorded=[], open_orders=[],
                          positions=before["holdings"], observed_positions=after["holdings"])
        restart_proof = dict(status="matched", prefix=restart_from.model_dump(), through=saved["end"],
                             before=before["cash"], after=after["cash"], positions=after["holdings"],
                             orders_preserved=len(old_orders), fills_preserved=len(old_fills),
                             no_open_orders=True, resend=False,
                             scope="saved_local_replay_prefix_not_live_broker_observation")
    detail = dict(metadata, reference=reference.model_dump(),
                  comparison_basis="independently_recomputed_requested_quantity_to_actual_paper_admission",
                  signal_basis="independent_same_version_replay",
                  expected_fee_basis="original_order_fee_parameters_for_requested_quantity",
                  independent=dict(status=compared["status"], first=compared["first"],
                                   sessions=len(points), account=proof["account"], distinct_accounts=True,
                                   fields=["inputs", "signal", "target", "limits", "fills", "fee", "cash", "nav"]),
                  restart_check=restart_proof,
                  decisions=[dict(day=row["day"], changes=row["changes"], gaps=row["gaps"],
                                  cash_gap=row["cash_gap"],
                                  orders=dict(reference=[v for v in expected_ids if v["day"] == row["day"]],
                                              actual=[v for v in actual_ids if v["day"] == row["day"]]))
                             for row in compared["rows"]])
    from src.paper.fees import decimal

    for day, point in sorted(points.items()):
        for trade in point["out"]["fills"]:
            if trade.get("net") and trade.get("filled") is not None and trade["net"] != trade["filled"]:
                volume = frames[day][trade["symbol"]]["volume"]
                cap = int(decimal(volume) * decimal(config.participation))
                detail["first_capacity_gap"] = dict(
                    day=day, symbol=trade["symbol"], requested=trade["net"], filled=trade["filled"],
                    remaining=trade["net"] - trade["filled"], fee=trade["fee"], volume=volume,
                    participation=config.participation, cap=cap,
                    reason="daily_volume_cap_binds" if abs(trade["filled"]) == cap < abs(trade["net"])
                    else "other_or_unknown_constraints",
                    basis="historical_full_day_volume_proxy_not_observed_open_auction_liquidity")
                break
        if "first_capacity_gap" in detail:
            break
    return Replay(expected=Stream(source="backtest", events=expected, **shared),
                  actual=Stream(source="paper", events=actual, **shared), restart=restart), detail
