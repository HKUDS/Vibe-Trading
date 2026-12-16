"""Saved-account adapter for both daily and intraday execution decisions."""

from decimal import Decimal
from uuid import uuid4

from src.research_lab.provenance import evidence_json

from . import fx
from .fees import calculate
from .ledger import encode, timestamp
from .matching.execution import execute
from .orders import available, positions_for


def finish(ledger, order, instant, reason):
    """Record the terminal status of an unfilled order.

    Args:
        ledger: Active saved ledger transaction.
        order: Order row at the execution boundary.
        instant: Effective time.
        reason: Rejection or cancellation code.
    """
    status = "cancelled" if order["status"] == "cancel_pending" else "expired"
    ledger.connection.execute(
        "UPDATE orders SET status=?, reason_code=? WHERE id=?", (status, reason, order["id"])
    )
    ledger.event(order["account_id"], instant, "expired", reason, {"order_id": order["id"]})


def book(ledger, account, order, day, instant, price, source) -> bool:
    """Commit an accepted fill and its inventory lots in the caller's transaction.

    Args:
        ledger: Active saved ledger transaction.
        account: Account row.
        order: Order row with the actual quantity for this fill.
        day: Market-local trading date.
        instant: Execution time.
        price: Matched price.
        source: Data source for the fill receipt.

    Returns:
        Whether the match was committed.
    """
    db = ledger.connection
    account_id = account["id"]
    symbol = order["symbol"]
    currency = order["currency"]
    qty = order["qty"]
    buying = order["side"] == "buy"
    fee = calculate(
        evidence_json(order["fee_params"]),
        order["market"],
        day,
        order["side"],
        qty,
        price,
        is_etf=bool(order["is_etf"]),
    )
    cash = ledger.cash(account_id, currency)
    positions = positions_for(db, account_id, symbol)
    standard = next((row for row in positions if not row["lot_gap_date"]), None)
    # Buys update the standard lot. Sells can consume all eligible lots.
    held = (standard["qty"] if standard else 0) if buying else sum(row["qty"] for row in positions)
    result = execute(
        order["side"], qty, price, fee.total, cash=cash, held=held,
        available=sum(available(row, day) for row in positions),
        basis=Decimal(standard["avg_cost"]) if standard else Decimal(0),
        spendable=fx.spendable(ledger, account_id, currency) if buying else None,
        cash_first=True,
    )
    if result.rejection:
        finish(ledger, order, instant, result.rejection)
        return False
    if buying:
        restricted = day.isoformat() if order["market"] == "cn_a" else None
        sellable = available(standard, day) if standard else 0
        if restricted is None:
            sellable += qty
        db.execute(
            """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty,restricted_on)
            VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(account_id,symbol,lot_gap_date) DO UPDATE SET
            qty=excluded.qty, avg_cost=excluded.avg_cost, available_qty=excluded.available_qty,
            restricted_on=excluded.restricted_on""",
            (account_id, symbol, order["market"], currency, result.quantity, str(result.basis), sellable, restricted),
        )
    else:
        remaining = qty
        for position in positions:
            sellable = available(position, day)
            sold = min(sellable, remaining)
            if not sold:
                continue
            key = (account_id, symbol, position["lot_gap_date"])
            if sold == position["qty"]:
                db.execute("DELETE FROM positions WHERE account_id=? AND symbol=? AND lot_gap_date=?", key)
            else:
                db.execute(
                    """UPDATE positions SET qty=?,available_qty=? WHERE account_id=? AND symbol=? AND lot_gap_date=?""",
                    (position["qty"] - sold, sellable - sold, *key),
                )
            remaining -= sold
    ledger.set_cash(account_id, currency, result.cash)
    db.execute(
        """INSERT INTO fills(id,order_id,account_id,session_date,fill_instant,price,qty,fee,fee_breakdown,
        data_source,rules_version) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            uuid4().hex,
            order["id"],
            account_id,
            day.isoformat(),
            timestamp(instant),
            str(price),
            qty,
            str(fee.total),
            encode(fee.breakdown),
            source,
            account["rules_version"],
        ),
    )
    db.execute("UPDATE orders SET status='filled', reason_code=NULL WHERE id=?", (order["id"],))
    return True
