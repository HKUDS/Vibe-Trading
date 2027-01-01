"""Bridge an anonymous parent order to the Lab depth simulator."""

from datetime import datetime, UTC
from typing import Literal
from .review_market import Evidence, Text, Price


class Tape(Evidence):
    origin: Literal["imports", "execution", "simulation"]
    order: Text
    source: Text
    initial_cash: Price
    depth: dict


def orders(case, result):
    """Return only orders with a known direction, instrument and parent quantity."""
    rows = []
    if case.execution and case.execution.actual.currency == "USD":
        for e in case.execution.actual.events:
            if e.stage == "order" and e.order and e.quantity and e.side:
                rows.append(
                    dict(
                        origin="execution",
                        order=e.order,
                        quantity=e.quantity,
                        side=e.side,
                        symbol=e.symbol,
                        capital=case.execution.actual.capital,
                        at=e.at.isoformat() if e.at else None,
                    )
                )
    if case.imports and case.imports.currency == "USD":
        for r in result["imports"]["orders"]:
            if "symbol" in r:
                rows.append(
                    dict(
                        origin="imports",
                        order=r["order"],
                        symbol=r["symbol"],
                        quantity=r["quantity"],
                        side=r["side"],
                        at=None,
                    )
                )
    if case.simulation and case.simulation.currency == "USD":
        for i, r in enumerate(result["simulation"]["twap"]["rows"]):
            if r.get("side") == "buy":
                rows.append(
                    dict(
                        origin="simulation",
                        order=str(i + 1),
                        symbol=case.simulation.symbol,
                        quantity=r["scheduled"],
                        side="buy",
                        capital=case.simulation.cash,
                        at=None,
                    )
                )
    return [
        dict(**r, gaps=["depth", "latency"] + ([] if r["at"] else ["order_time"]))
        for r in rows
        if r["symbol"].endswith(".US")
    ]


def depth(tape, parents):
    """No daily bars or execution timestamps may stand in for a venue queue."""
    from src.paper.tape import ExecutionRequest, compare_execution

    matches = [r for r in parents if r["origin"] == tape.origin and r["order"] == tape.order]
    if len(matches) != 1:
        raise ValueError("select exact parent order")
    row = matches[0]
    if row.get("capital", tape.initial_cash) != tape.initial_cash or not float(row["quantity"]).is_integer():
        raise ValueError("capital or quantity mismatch")
    if set(tape.depth) - {"observations", "passive", "tick", "fee_per_unit", "route", "participation"}:
        raise ValueError("supply only observed depth and venue terms")
    req = ExecutionRequest.model_validate(
        dict(**tape.depth, symbol=row["symbol"][:-3], kind="equity", initial_cash=tape.initial_cash)
    )
    first = req.observations[0]
    if (
        not first.bids
        or first.target != (1 if row["side"] == "buy" else -1) * row["quantity"]
        or any(o.target is not None for o in req.observations[1:])
        or not (req.route or req.passive)
    ):
        raise ValueError("provide observed queue, timing and signed parent quantity")
    if row["at"] and datetime.fromtimestamp(first.decided_at / 1e9, UTC) != datetime.fromisoformat(row["at"]):
        raise ValueError("decision time mismatch")
    report = compare_execution(req)
    return dict(
        parent=row,
        source=tape.source,
        engine=report["engine"],
        version=report["version"],
        request_sha256=report["request_sha256"],
        identical=report["identical"],
        differences=report["differences"],
        orders=report["batch"]["orders"],
        fills=report["batch"]["fills"],
    )
