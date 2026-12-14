"""Manual single-order admission, idempotency, and cancellation."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import InvalidOperation
import json
from uuid import uuid4

from .calendar import execution_time
from .fees import calculate, decimal, snapshot
from .fill import HK_DEFAULT_LOT, price_tick, size_allowed
from .ledger import Ledger, encode, timestamp
from .prices import InstrumentError, Prices, instrument_from_row, last_completed_day, lookup, normalize

LOOKBACK = timedelta(days=400)
_OPEN = "'open','cancel_pending'"


@dataclass(frozen=True)
class OrderResult:
    """Order admission or cancellation result with a stable reason code."""

    order_id: str | None = None
    status: str = "rejected"
    reason: str | None = None
    duplicate: bool = False


def positions_for(db, account_id, symbol):
    """Read the security's acquisition batches in debit order."""
    return db.execute(
        """SELECT * FROM positions WHERE account_id=? AND symbol=?
        ORDER BY lot_gap_date='', lot_gap_date""",
        (account_id, symbol),
    ).fetchall()


def available(position, fill_day: date) -> int:
    """Return sellable shares on a market session, releasing earlier purchases."""
    restricted = position["restricted_on"]
    return (
        position["qty"]
        if restricted is None or restricted < fill_day.isoformat()
        else position["available_qty"]
    )


def submit(
    ledger: Ledger,
    prices: Prices,
    account_id: str,
    *,
    symbol: str,
    side: str,
    qty: int,
    client_order_id: str,
    as_of: datetime,
    order_type: str = "market",
    limit_price=None,
    lot_size: int | None = None,
    note: str | None = None,
    source: str = "user",
    deadline: float | None = None,
    metadata=lookup,
) -> OrderResult:
    """Submit one manual order for exactly one future execution opportunity.

    Args:
        ledger: Injected account store.
        prices: Raw daily price reader.
        account_id: Account placing the order.
        symbol: Spot stock or ETF code.
        side: Buy or sell.
        qty: Integer share quantity.
        client_order_id: Idempotency key for this order.
        as_of: Aware submission time.
        order_type: Market or limit.
        limit_price: Required for limit orders.
        lot_size: Optional positive Hong Kong board lot.
        note: Optional order note.
        source: Origin of the manual request.
        deadline: Absolute monotonic deadline for source work.
        metadata: Instrument-master reader.

    Returns:
        Accepted, duplicate, or synchronously rejected result.
    """
    db = ledger.connection
    stamp = timestamp(as_of)

    def reject(reason):
        ledger.event(account_id, as_of, "rejection", reason, {"client_order_id": client_order_id})
        ledger.bump(account_id)
        return OrderResult(reason=reason)

    def reject_transaction(reason):
        with ledger.transaction():
            return reject(reason)

    try:
        normalized, market = normalize(symbol)
    except InstrumentError as exc:
        return reject_transaction(str(exc))
    if type(qty) is not int or not 0 < qty <= 2**63 - 1 or side not in {"buy", "sell"}:
        return reject_transaction("invalid_qty")
    if lot_size is not None and (market != "hk" or type(lot_size) is not int or lot_size <= 0):
        return reject_transaction("lot_size")
    try:
        limit = decimal(limit_price) if limit_price is not None else None
        valid_price = (
            order_type == "market"
            and limit is None
            or order_type == "limit"
            and limit is not None
            and limit > 0
        )
    except (InvalidOperation, ValueError):
        valid_price = False
    if not valid_price:
        return reject_transaction("invalid_price_tick")
    if not isinstance(client_order_id, str) or not client_order_id.strip():
        return reject_transaction("invalid_client_order_id")
    request = encode(
        [normalized, side, qty, order_type, str(limit.normalize()) if limit else None, lot_size, note]
    )

    def prior_result():
        prior = db.execute(
            "SELECT * FROM orders WHERE account_id=? AND client_order_id=?", (account_id, client_order_id)
        ).fetchone()
        if prior and prior["request_hash"] == request:
            return OrderResult(prior["id"], prior["status"], prior["reason_code"], True)
        if prior:
            return reject("client_order_id_conflict")
        return None

    if db.execute(
        "SELECT 1 FROM orders WHERE account_id=? AND client_order_id=?", (account_id, client_order_id)
    ).fetchone():
        with ledger.transaction():
            return prior_result()
    account = ledger.account(account_id)
    if json.loads(account["initial_state"]).get("interval") == "5m":
        from .matching.data_5m import is_supported_five_minute_symbol

        if not is_supported_five_minute_symbol(normalized):
            return reject_transaction("unsupported_five_minute_symbol")
    if account["mode"] != "manual":
        return reject_transaction("strategy_account")

    stored = db.execute("SELECT * FROM symbols WHERE symbol=?", (normalized,)).fetchone()
    try:
        instrument = instrument_from_row(stored) if stored else metadata(normalized, market, deadline)
    except InstrumentError as exc:
        return reject_transaction(str(exc))
    tick = price_tick(instrument)
    if limit is not None and tick is not None and limit % tick:
        return reject_transaction("invalid_price_tick")
    time = execution_time(market, as_of)
    if instrument.listing_date and time.session.day < instrument.listing_date:
        return reject_transaction("unsupported_instrument")
    end = last_completed_day(market, as_of)
    bars = (
        prices.read({normalized: market}, end - LOOKBACK, end, as_of, deadline=deadline)[normalized]
        if side == "buy"
        else {}
    )
    latest = bars[max(bars)] if bars else None
    if side == "buy" and latest is None and limit is None and instrument.listing_date != time.session.day:
        return reject_transaction("data_unavailable")

    with ledger.transaction():
        if result := prior_result():
            return result
        account = ledger.account(account_id)
        if account["mode"] != "manual":
            return reject("strategy_account")
        if account["cursor_utc"] > stamp:
            return reject("settlement_stuck")
        if json.loads(account["initial_state"]).get("interval") == "5m":
            from .matching.data_5m import MAX_FIVE_MINUTE_SYMBOLS

            others = db.execute(
                f"""SELECT count(DISTINCT symbol) FROM orders WHERE account_id=? AND symbol<>?
                AND status IN ({_OPEN})""", (account_id, normalized)
            ).fetchone()[0]
            if others >= MAX_FIVE_MINUTE_SYMBOLS:
                return reject("five_minute_symbol_limit")
        positions = positions_for(db, account_id, normalized)
        held = sum(row["qty"] for row in positions)
        lots = json.loads(account["hk_lot_sizes"])
        hk_lot = lot_size or lots.get(normalized, HK_DEFAULT_LOT)
        if not size_allowed(instrument, side, qty, held, hk_lot):
            return reject("lot_size")
        if side == "sell":
            reserved = db.execute(
                f"SELECT qty FROM orders WHERE account_id=? AND symbol=? AND side='sell' AND status IN ({_OPEN})",
                (account_id, normalized),
            ).fetchall()
            pending = sum(row["qty"] for row in reserved)
            if qty + pending > held:
                return reject("insufficient_position")
            if qty + pending > sum(available(row, time.session.day) for row in positions):
                return reject("t_plus_1")

        params = snapshot(
            account["fee_schedule"], market, json.loads(account["fee_overrides"]).get(market, {})
        )
        if side == "buy":
            estimate = latest.close if latest else limit
            estimate = min(limit, estimate) if limit is not None else estimate
            from .fx import spendable

            cash = spendable(ledger, account_id, instrument.currency)
            if estimate is None:
                required = decimal("0.01")
            else:
                required = (
                    estimate * qty
                    + calculate(
                        params, market, time.session.day, side, qty, estimate, is_etf=instrument.is_etf
                    ).total
                )
            if cash < required:
                return reject("insufficient_cash")

        if market == "hk":
            if lot_size is not None and lots.get(normalized) != lot_size:
                lots[normalized] = lot_size
                db.execute("UPDATE accounts SET hk_lot_sizes=? WHERE id=?", (encode(lots), account_id))
                ledger.event(
                    account_id, as_of, "lifecycle", "lot_size", {"symbol": normalized, "size": hk_lot}
                )
            elif normalized not in lots:
                ledger.event(
                    account_id, as_of, "warning", "lot_assumption", {"symbol": normalized, "size": hk_lot}
                )
        db.execute(
            """INSERT OR IGNORE INTO symbols(symbol, market, currency, listing_date, is_etf)
            VALUES (?, ?, ?, ?, ?)""",
            (
                normalized,
                market,
                instrument.currency,
                instrument.listing_date.isoformat() if instrument.listing_date else None,
                int(instrument.is_etf),
            ),
        )
        order_id = uuid4().hex
        db.execute(
            """INSERT INTO orders(fee_params,id,account_id,client_order_id,request_hash,symbol,side,qty,type,
            limit_price,submitted_at,next_fill_instant,session_date,phase,commitment_utc,status,note,source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?)""",
            (
                encode(params),
                order_id,
                account_id,
                client_order_id,
                request,
                normalized,
                side,
                qty,
                order_type,
                str(limit) if limit is not None else None,
                stamp,
                timestamp(time.instant),
                time.session.day.isoformat(),
                time.phase,
                timestamp(time.commitment),
                note,
                source,
            ),
        )
        ledger.bump(account_id)
        return OrderResult(order_id, "open")


def cancel(ledger: Ledger, account_id: str, order_id: str, as_of: datetime) -> OrderResult:
    """Cancel an uncommitted order or record the first late cancellation request."""
    stamp = timestamp(as_of)
    with ledger.transaction() as db:
        order = db.execute(
            "SELECT * FROM orders WHERE account_id=? AND id=?", (account_id, order_id)
        ).fetchone()
        if order is None:
            return OrderResult(reason="order_not_found")
        if order["status"] != "open":
            return OrderResult(order_id, order["status"], order["reason_code"], True)
        status = "cancelled" if stamp < order["commitment_utc"] else "cancel_pending"
        db.execute("UPDATE orders SET status=?, cancel_requested_at=? WHERE id=?", (status, stamp, order_id))
        ledger.event(account_id, as_of, "lifecycle", status, {"order_id": order_id})
        ledger.bump(account_id)
        return OrderResult(order_id, status)
