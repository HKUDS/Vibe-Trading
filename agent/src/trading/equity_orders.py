"""Commitments on ordinary USD stock limits."""

from __future__ import annotations

import math
from decimal import Decimal, DecimalException


def limit_commitment(side, quantity, filled, price, *, partial: bool) -> dict:
    """Separate gross buy exposure from shares committed to sales.

    Args:
        side: Ordinary BUY or SELL after verifying the stock contract.
        quantity: Original share count.
        filled: Executed shares reported by the same order.
        price: USD limit price per share.
        partial: Whether the broker reports a partially filled order.

    Returns:
        Buy exposure or an exact sale quantity, empty for ambiguous evidence.
        Only the live gate can match sales against a fresh long position.
    """
    try:
        total, done, limit = (Decimal(str(x)) for x in (quantity, filled, price))
        if (not all(x.is_finite() for x in (total, done, limit))
                or not 0 <= done < total or limit <= 0 or (done > 0) != partial):
            return {}
        remaining = total - done
        value = float(remaining * limit)
        if not math.isfinite(value) or value <= 0 or not 0 < float(remaining) < math.inf:
            return {}
        if side == "SELL":
            return {"pending_sell_qty": format(remaining.normalize(), "f")}
        return {"reserved_usd": value} if side == "BUY" else {}
    except (DecimalException, OverflowError):
        return {}


def alpaca_commitment(row: dict) -> dict:
    """Inspect an Alpaca order from either the TAP or SDK adapter.

    Args:
        row: Normalized open order with broker-provided instrument metadata.

    Returns:
        A limit commitment or an empty mapping requiring reconciliation.
    """
    if (row.get("asset_class") != "us_equity" or row.get("order_class") not in ("simple", "")
            or row.get("has_legs") is not False or row.get("side") not in ("buy", "sell")
            or row.get("order_type") != "limit" or row.get("notional") is not None
            or row.get("status") not in ("accepted", "new", "partially_filled", "pending_new")):
        return {}
    return limit_commitment(
        row["side"].upper(), row.get("quantity"), row.get("filled_qty"), row.get("limit_price"),
        partial=row["status"] == "partially_filled",
    )
