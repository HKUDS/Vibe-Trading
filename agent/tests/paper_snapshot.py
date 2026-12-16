"""Stable replay comparisons for paper order tests."""

from src.paper.matching.order_lifecycle import OrderBook


def replay_snapshot(book: OrderBook) -> dict[str, dict[str, object]]:
    """Render the book as a JSON-ready, replay-comparable snapshot.

    Keys are sorted so two runs over identical inputs produce identical
    snapshots; Decimal values are rendered as strings (JCS-safe, like the
    engine's wire format).
    """
    snapshot: dict[str, dict[str, object]] = {}
    for order_id in sorted(book.orders):
        state = book.orders[order_id]
        snapshot[order_id] = {
            "status": state.status,
            "filled_qty": str(state.filled_qty),
            "avg_fill_price": (
                None if state.avg_fill_price is None else str(state.avg_fill_price)
            ),
            "fills": [
                {"qty": str(f.qty), "price": str(f.price)} for f in state.fills
            ],
        }
    return snapshot
