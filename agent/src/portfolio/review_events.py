"""Replay scoped, enriched Futu and generic journal CSVs without a broker connection."""

import csv
from datetime import datetime
from io import StringIO
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, Field, TypeAdapter

from .review_market import Currency, Evidence, Text, identity


class Import(Evidence):
    format: Literal["generic", "futu"]
    source: Text
    account: Text
    environment: Literal["paper", "live"]
    currency: Currency
    timezone: Text
    cutoff: AwareDatetime
    cursor: int | None = Field(None, ge=0, strict=True)
    disconnected_at: AwareDatetime | None = None
    restored_at: AwareDatetime | None = None
    restored_positions: dict[Text, float] | None = None
    csv_text: str = Field(min_length=1, max_length=500000)


def events(request):
    """Rebuild the selected receipt-time prefix in event order, once per fill ID."""
    import pandas as pd
    from src.tools.trade_journal_parsers import parse_generic, parse_futu
    from .review_journal import Fill

    try:
        zone = ZoneInfo(request.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("timezone") from exc
    schema = TypeAdapter(AwareDatetime)
    indexed = {}
    duplicates = deferred = 0
    conflicts = set()
    table = csv.DictReader(StringIO(request.csv_text))
    if not table.fieldnames or len(set(table.fieldnames)) != len(table.fieldnames):
        raise ValueError("csv_header")
    required = (
        {"Date", "Time", "Symbol", "Quantity", "Price"}
        if request.format == "futu"
        else {"datetime", "symbol", "quantity", "price"}
    )
    if not required.issubset(table.fieldnames):
        raise ValueError("csv_header")
    for i, row in enumerate(table):
        if None in row or None in row.values() or i >= 5000:
            raise ValueError("csv_shape")
        if any(row.get(k) != getattr(request, k) for k in ("source", "account", "environment", "currency")):
            raise ValueError("account_scope")
        received = schema.validate_python(row.get("received_at"))
        if received > request.cutoff:
            deferred += 1
            continue
        action = row.get("event")
        order = row.get("order_id")
        uid = row.get("fill_id") if action == "fill" else row.get("event_id")
        if not order or not uid or action not in ("fill", "cancel", "unknown"):
            conflicts.add("unknown_event")
            continue
        if request.format == "futu":
            naive = datetime.fromisoformat(row["Date"] + "T" + row["Time"])
            if (
                naive.tzinfo
                or naive.replace(tzinfo=zone, fold=0).utcoffset() != naive.replace(tzinfo=zone, fold=1).utcoffset()
            ):
                raise ValueError("ambiguous_time")
            at = naive.replace(tzinfo=zone)
        else:
            at = schema.validate_python(row.get("datetime"))
        if received < at:
            raise ValueError("receipt_before_event")
        key = (action, uid)
        values = dict(row)
        values.pop("received_at")
        if key in indexed:
            prior = indexed[key]
            if prior[2] != values:
                conflicts.add("conflicting_id")
            else:
                duplicates += 1
            if received >= prior[1]:
                continue
        indexed[key] = (at, received, values)
    sequences = []
    if request.cursor is not None:
        sequences = sorted(int(r[2]["sequence"]) for r in indexed.values() if r[2].get("sequence", "").isdigit())
        if len(sequences) != len(indexed) or any(v != request.cursor + 1 + i for i, v in enumerate(sequences)):
            conflicts.add("sequence_gap")
    if request.disconnected_at or request.restored_at or request.restored_positions is not None:
        if (
            not request.disconnected_at
            or not request.restored_at
            or not request.disconnected_at <= request.restored_at <= request.cutoff
            or request.restored_positions is None
            or request.cursor is None
        ):
            conflicts.add("missing_recovery_snapshot")
    rows = []
    totals = {}
    positions = {}
    parser = parse_futu if request.format == "futu" else parse_generic
    for (kind, uid), (at, received, row) in sorted(
        indexed.items(), key=lambda kv: (kv[1][0], kv[0][0] != "fill", kv[0][1])
    ):
        order = row["order_id"]
        state = totals.setdefault(order, dict(order=order, filled=0, fees=0, status="unknown"))
        qty = TypeAdapter(float).validate_python(row.get("order_qty"))
        if not 0 < qty <= 1e12 or state.setdefault("quantity", qty) != qty:
            conflicts.add("quantity_conflict")
        info = dict(event=kind, order=order, id=uid, at=at.isoformat(), received_at=received.isoformat())
        rows.append(info)
        if kind != "fill":
            state["status"] = "canceled" if kind == "cancel" else "unknown"
            if kind == "unknown":
                conflicts.add("unknown_order")
            continue
        parsed = parser(pd.DataFrame([row]), strict_cash=True)
        if len(parsed) != 1 or not identity(parsed[0].symbol, request.currency):
            raise ValueError("fill_identity")
        trade = parsed[0]
        fill = Fill(
            at=at,
            side=trade.side,
            price=float(trade.price),
            fee=float(trade.fee),
            quantity=float(trade.quantity),
            lot_id=uid,
        )
        if (
            state.setdefault("symbol", trade.symbol) != trade.symbol
            or state.setdefault("side", trade.side) != trade.side
            or state["status"] == "canceled"
        ):
            conflicts.add("order_conflict")
        state["filled"] += fill.quantity
        state["fees"] += fill.fee
        if state["filled"] > qty:
            conflicts.add("overfill")
        state["status"] = "filled" if state["filled"] == qty else "partial"
        positions[trade.symbol] = positions.get(trade.symbol, 0) + (1 if fill.side == "buy" else -1) * fill.quantity
        info.update(symbol=trade.symbol, quantity=fill.quantity, price=fill.price, fee=fill.fee, side=fill.side)
    if request.restored_at and request.restored_positions is not None:
        recovered = {}
        for r in rows:
            if r["event"] == "fill" and schema.validate_python(r["at"]) <= request.restored_at:
                recovered[r["symbol"]] = (
                    recovered.get(r["symbol"], 0) + (1 if r["side"] == "buy" else -1) * r["quantity"]
                )
        if recovered != request.restored_positions:
            conflicts.add("recovery_mismatch")
    for state in totals.values():
        state["unfilled"] = state["quantity"] - state["filled"]
        state["resting"] = (
            0 if state["status"] == "canceled" else None if state["status"] == "unknown" else state["unfilled"]
        )
    return dict(
        cursor=sequences[-1] if sequences and not conflicts else None,
        status="incomplete" if conflicts else "matched" if sequences else "unknown",
        source=request.source,
        environment=request.environment,
        currency=request.currency,
        cutoff=request.cutoff.isoformat(),
        duplicates=duplicates,
        deferred=deferred,
        rows=rows,
        conflicts=sorted(conflicts),
        positions=None if conflicts else positions,
        orders=[] if conflicts else list(totals.values()),
        resend=False,
    )
