"""Pending simulation receipts, isolated per connector and runtime. No broker I/O."""

from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from src.config.paths import get_runtime_root
from src.trading.order_terms import order_terms_error


class LocalOrders:
    """Persist pending orders for a fixed built-in connector without inferring fills."""

    def __init__(self, connector: str):
        self.connector = connector
        self.prefix = {"longbridge": "LB", "dhan": "DH", "shoonya": "SH", "zerodha": "ZE"}[connector]

    def _path(self):
        return get_runtime_root() / "paper" / f"{self.connector}_simulation.db"

    def place(self, config, *, notional, **terms):
        """Save an unfilled instruction.

        Args:
            config: Adapter configuration.
            notional: Unsupported cash sizing.
            terms: Validated symbol, side, quantity and adapter-specific fields.

        Returns:
            Local receipt or refusal.
        """
        if config.profile != "paper" or config.environment != "paper" or notional is not None:
            return {"status": "error", "error": "Use a paper profile and specify quantity only."}
        kind = terms["order_type"]
        price = terms["limit_price"]
        error = order_terms_error(self.connector, "paper", kind, price, terms["time_in_force"])
        if error:
            return {"status": "error", "error": error}
        receipt = {
            **terms, "limit_price": float(price) if price is not None else None,
            "status": "ok", "order_id": f"PAPER-{self.prefix}-{uuid4().hex}",
            "order_status": "simulated_pending", "paper_guard": "simulated_locally",
            "is_paper": True, "profile": config.profile, "created_at": datetime.now(timezone.utc).isoformat(),
        }
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, symbol TEXT, receipt TEXT)")
            db.execute("INSERT INTO pending VALUES (?, ?, ?)",
                       (receipt["order_id"], receipt["symbol"], json.dumps(receipt, allow_nan=False)))
        return receipt

    def simulated_orders(self, config, *, include_executions=False):
        """List local instructions in submission order.

        Args:
            config: Selected simulation profile.
            include_executions: Include the empty execution list.

        Returns:
            Pending receipts for this connector and runtime only.
        """
        if config.profile != "paper" or config.environment != "paper":
            return {"status": "error", "error": "Select a paper profile."}
        orders = []
        path = self._path()
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                for row in db.execute("SELECT receipt FROM pending ORDER BY rowid"):
                    receipt = json.loads(row[0])
                    orders.append({**receipt, "status": receipt["order_status"]})
        return {"status": "ok", "open_orders": orders, "profile": config.profile,
                "paper_guard": "simulated_locally", **({"executions": []} if include_executions else {})}

    def cancel(self, config, order_id, symbol):
        """Remove one outstanding local receipt atomically.

        Args:
            config: Selected simulation profile.
            order_id: Issued local ID.
            symbol: Optional listing that must match.

        Returns:
            Local cancellation or refusal for unknown or previously cancelled IDs.
        """
        if config.profile != "paper" or config.environment != "paper":
            return {"status": "error", "error": "Select a paper profile."}
        clean_id = str(order_id or "").strip()
        listing = str(symbol).strip().upper() if symbol is not None else None
        path = self._path()
        if clean_id and path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
                changed = db.execute(
                    "DELETE FROM pending WHERE id=? AND (? IS NULL OR symbol=?)", (clean_id, listing, listing)
                ).rowcount
                if changed == 1:
                    return {"status": "ok", "order_id": clean_id, "profile": config.profile,
                            "order_status": "simulated_cancelled", "paper_guard": "simulated_locally",
                            "is_paper": True, "cancelled": True, "symbol": listing}
        return {"status": "error", "error": "Order was not issued by this paper simulator or is no longer pending "
                "for that symbol. Check the local open orders and broker orders separately."}
