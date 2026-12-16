"""Structural checks shared by Kite and Noren account reads."""

from decimal import Decimal, InvalidOperation
import math


def numeric(value, *, whole=False):
    """Check broker numeric fields without substituting zero.

    Args:
        value: Broker field, possibly a numeric string.
        whole: Require an exact whole number for a share count.

    Returns:
        Whether the field is finite and representable by the reader.
    """
    try:
        number = Decimal(str(value))
        return number.is_finite() and math.isfinite(float(number)) and (
            not whole or number == number.to_integral_value() == int(float(number))
        )
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return False


def order_state(value):
    """Classify a broker status without dropping unfamiliar active orders.

    Args:
        value: Raw broker status.

    Returns:
        Open, filled or closed classification, or None for unknown states.
    """
    status = "_".join(str(value).upper().split())
    if status in {
        "OPEN", "PENDING", "TRIGGER_PENDING", "OPEN_PENDING", "VALIDATION_PENDING",
        "AMO_REQ_RECEIVED", "PUT_ORDER_REQ_RECEIVED", "MODIFY_VALIDATION_PENDING",
        "MODIFY_PENDING", "MODIFY_REQUEST_RECEIVED", "CANCEL_PENDING", "PARTIALLY_FILLED",
    }:
        return "open"
    if status in {"COMPLETE", "FILLED"}:
        return "filled"
    if status in {"REJECTED", "CANCELLED", "CANCELED", "EXPIRED"}:
        return "closed"
    return None


def day_fills(orders, trades):
    """Reconcile individual fills against the earlier order book.

    Args:
        orders: Normalized order rows, including closed orders.
        trades: Normalized fills from the subsequent trade book read.

    Returns:
        Validated fills or None for inconsistent identity, quantity or price.
    """
    expected = {}
    for order in orders:
        key = order["order_id"]
        if not isinstance(key, str) or not key.strip() or key in expected:
            return None
        qty, filled = order["quantity"], order["filled_qty"]
        if qty <= 0 or not 0 <= filled <= qty:
            return None
        if order_state(order["status"]) == "filled":
            filled = qty
        expected[key] = [order, filled, qty]
    seen = set()
    for row in trades:
        if not all(isinstance(row[k], str) and row[k].strip()
                   for k in ("order_id", "trade_id", "exchange", "symbol")):
            return None
        key = row["exchange"], row["order_id"], row["trade_id"]
        if (key in seen or row["side"] not in ("buy", "sell")
                or not numeric(row["quantity"], whole=True) or float(row["quantity"]) <= 0
                or not numeric(row["price"]) or float(row["price"]) <= 0):
            return None
        seen.add(key)
        row["quantity"] = int(float(row["quantity"]))
        row["price"] = float(row["price"])
        # New orders can appear after the first request.
        if row["order_id"] in expected:
            order, minimum, remaining = expected[row["order_id"]]
            if (order["symbol"] != row["symbol"] or order["side"] != row["side"]
                    or order["exchange"] and order["exchange"] != row["exchange"]):
                return None
            expected[row["order_id"]] = [order, minimum - row["quantity"], remaining - row["quantity"]]
    if any(minimum > 0 or remaining < 0 for _, minimum, remaining in expected.values()):
        return None
    return trades
