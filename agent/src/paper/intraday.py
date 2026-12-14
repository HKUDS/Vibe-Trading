"""Replay completed A-share sessions into the same ledger as daily accounts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from . import corporate
from .booking import book, finish
from .calendar import READY_DELAY
from .fill import decide
from .matching.data_5m import MAX_FIVE_MINUTE_SYMBOLS, fetch_five_minute
from .matching.rules import CN_A_LOT_SHARES
from .matching.schema import DEFAULT_ORDER_VOLUME_RATIO, Order
from .matching.session_5m import match_bars
from .matching.volume_policy import executable_qty, limit_bar_cap
from .prices import instrument_from_row, previous_close


def session_frames(db, account, timeline, symbols, as_of, targets):
    """Load only completed sessions outside the ledger write transaction."""
    days = [s.day for _, _, phase, s in timeline if phase == "close" and s.closes + READY_DELAY <= as_of]
    if not days:
        return {}
    needed = {
        row[0]
        for row in db.execute(
            "SELECT DISTINCT symbol FROM orders WHERE account_id=? AND status IN ('open','cancel_pending') AND session_date<=?",
            (account["id"], max(days).isoformat()),
        )
    }
    if targets:
        needed.update(symbols)
    if not needed:
        return {}
    from .matching.data import _AUTO, _resolve_five_minute_loader

    loader = _resolve_five_minute_loader(_AUTO)
    if loader is None or len(needed) > MAX_FIVE_MINUTE_SYMBOLS:
        return {}
    facts = fetch_five_minute(
        tuple(sorted(needed)), min(days).isoformat(), max(days).isoformat(), loader=loader, warnings=[]
    )
    frames = {} if facts.fetch_failed else facts.bars_by_symbol
    return frames


def match_session(ledger, account, current, orders, data, frames):
    """Validate the session before booking any fill, then consume each bar once."""
    day = current.day
    timeline = {}
    references = {}
    for symbol in {order["symbol"] for order in orders}:
        daily = data.get(symbol, {})
        bars = frames.get(symbol, {}).get(day.isoformat())
        if day not in daily or bars is None or bars.empty:
            return "missing_five_minute_data"
        prior = previous_close(daily, day)
        reference = corporate.reference_close(ledger.connection, symbol, day, prior)
        if reference is None and prior is None:
            return "not_ready"
        references[symbol] = prior, reference
        for label, bar in bars.iterrows():
            # The matching loader canonicalizes to Shanghai-local bar ends.
            instant = label.to_pydatetime().replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(UTC)
            if current.opens < instant <= current.closes and bar["volume"] > 0:
                timeline.setdefault(instant, {})[symbol] = bar
    remaining = {row["id"]: row["qty"] for row in orders}
    by_id = {row["id"]: row for row in orders}
    requests = {
        oid: Order(row["symbol"], row["side"], row["qty"],
                   float(row["limit_price"]) if row["limit_price"] is not None else None)
        for oid, row in by_id.items()
    }

    def eligible(oid, instant):
        row = by_id[oid]
        if not remaining[oid]:
            return False
        if row["cancel_requested_at"] and datetime.fromisoformat(row["cancel_requested_at"]) <= instant:
            return False
        return row["source"] == "strategy" or datetime.fromisoformat(row["submitted_at"]) <= instant - timedelta(minutes=5)

    reasons = {}
    capacity = {}
    for instant, oid, bar, price in match_bars(timeline, requests, eligible):
        row = by_id[oid]
        symbol = row["symbol"]
        if price is None:
            reasons[oid] = "limit_not_reached"
            continue
        key = instant, symbol
        if key not in capacity:
            capacity[key] = limit_bar_cap(bar["volume"], DEFAULT_ORDER_VOLUME_RATIO, CN_A_LOT_SHARES)
        prior, reference = references[symbol]
        decision = decide(
            instrument_from_row(row),
            row["side"],
            "close",
            None,
            replace(data[symbol][day], close=price),
            prior,
            reference_close=reference,
        )
        if decision.reason:
            reasons[oid] = decision.reason
            continue
        qty = executable_qty(remaining[oid], capacity[key])
        if not qty:
            reasons[oid] = "volume_cap"
            continue
        if book(ledger, account, dict(row, qty=qty), day, instant, price, "tushare:5m"):
            remaining[oid] -= qty
            capacity[key] -= qty
        else:
            # The shared booking function has already recorded the rejection.
            remaining[oid] = 0
    for row in orders:
        oid = row["id"]
        if remaining[oid]:
            reason = "cancel_requested" if row["cancel_requested_at"] else reasons.get(oid, "session_end")
            finish(ledger, row, current.closes, reason)
            if remaining[oid] < row["qty"]:
                ledger.event(
                    account["id"],
                    current.closes,
                    "lifecycle",
                    "partial_fill",
                    {"order_id": oid, "remaining": remaining[oid]},
                )
    return None
