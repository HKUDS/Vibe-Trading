"""Translate trusted personal rules into targets from actual paper inventory."""

import pandas as pd

from src.quantlib.personal import features, score
from src.research_lab.provenance import evidence_json

from .ledger import encode

SOURCE = """from src.quantlib.personal import generate


class SignalEngine:
    def __init__(self, model=None):
        self.model = model

    def generate(self, data_map):
        return generate(data_map, self.model)
"""


def observations(model, frames, days):
    """Produce ranked entries from prior closes for each session.

    Args:
        model: Frozen personal model.
        frames: Chronological OHLCV data including warmup.
        days: Requested decision dates.

    Returns:
        Per-day ranked matches and preceding marks, independent of positions.
    """
    reference = frames[model["benchmark"]]["close"]
    ranks = {code: score(features(frames[code], reference), model["leaves"]) for code in model["universe"]}
    output = {}
    for day in days:
        index = reference.index.searchsorted(pd.Timestamp(day)) - 1
        if index < 0:
            raise ValueError("insufficient_history")
        prior = reference.index[index]
        pool = sorted(c for c, first in model["universe"].items() if first <= prior.date().isoformat())
        ranked, marks = [], {}
        for code in pool:
            if prior not in ranks[code].index:
                continue
            rank = ranks[code].at[prior]
            if pd.notna(rank):
                ranked.append((int(rank), code))
            marks[code] = float(frames[code].at[prior, "close"])
        output[day] = {"input_through": prior.date().isoformat(), "ranked": [c for _, c in sorted(ranked)], "pool": pool, "marks": marks}
    return output


def plan(ledger, account, day, observation):
    """Resolve exits and entries against prior simulated fills.

    Args:
        ledger: Paper simulation store.
        account: Active strategy account.
        day: Local trading date.
        observation: Frozen pre-open rankings and marks.

    Returns:
        Weights and tentative rule state for post-fill reconciliation.
    """
    db = ledger.connection
    model = evidence_json(account["strategy_config"])["signal_parameters"]["model"]
    key = (account["id"], account["binding_id"])
    row = db.execute(
        """SELECT state FROM personal_state WHERE account_id=? AND binding_id=?""", key
    ).fetchone()
    state = evidence_json(row[0]) if row else {"tokens": 0, "active": {}}
    held = {p[0] for p in db.execute("SELECT symbol FROM positions WHERE account_id=?", (key[0],))}
    pool = sorted(set(observation["pool"]) - held)
    state["tokens"] += model["rate"] * len(pool)
    weights = {code: 0.0 for code in model["universe"]}
    for code in sorted(held):
        lot = state["active"].get(code)
        if lot is None:
            raise ValueError("missing_inherited_position_history")
        price = observation["marks"].get(code)
        if price is not None:
            event = db.execute(
                "SELECT ratio FROM corporate_events WHERE symbol=? AND ex_date=?", (code, day.isoformat())
            ).fetchone()
            if event:
                price /= float(event[0])
        lot["age"] += 1
        if price is not None:
            lot["high"] = max(lot["high"], price)
            if price < lot["high"] * (1 - model["stop"]):
                lot["exiting"] = True
        if lot["age"] >= model["hold"]:
            lot["exiting"] = True
        if not lot.get("exiting"):
            weights[code] = model["weight"]
    ranked = [c for c in observation["ranked"] if c in pool]
    for c in ranked[: min(int(state["tokens"]), model["cap"])]:
        weights[c] = model["weight"]
    return weights, state, pool


def reconcile(ledger, account, current, state, pool):
    """Consume frequency allowance only for buys that filled.

    Args:
        ledger: Paper simulation store in the current transaction.
        account: Active account.
        current: Exchange session.
        state: Updated counters and prior inventory.
        pool: Risk set before this open.
    """
    db = ledger.connection
    aid = account["id"]
    held = {row[0] for row in db.execute("SELECT symbol FROM positions WHERE account_id=?", (aid,))}
    buys = sorted(held - state["active"].keys())
    state["tokens"] -= len(buys)
    state["active"] = {c: state["active"].get(c, {"age": 0, "high": 0}) for c in sorted(held)}
    db.execute(
        "INSERT OR REPLACE INTO personal_state VALUES(?,?,?)", (aid, account["binding_id"], encode(state))
    )
    if buys:
        ledger.event(
            aid,
            current.opens,
            "strategy",
            "personal_entries",
            {"day": current.day.isoformat(), "pool": pool, "buys": buys},
        )


def transfer(ledger, account, current, moves):
    """Apply verified external share movements before strategy decisions.

    Args:
        ledger: Active settlement transaction.
        account: Bound shadow ledger account.
        current: Effective session.
        moves: Signed quantities and frozen prior-session values by symbol.

    Returns:
        False without changing holdings if any leg is not reproducible.
    """
    from decimal import Decimal

    db = ledger.connection
    aid = account["id"]
    key = (aid, account["binding_id"])
    model = evidence_json(account["strategy_config"])["signal_parameters"]["model"]
    state = evidence_json(
        db.execute("SELECT state FROM personal_state WHERE account_id=? AND binding_id=?", key).fetchone()[0]
    )
    pending = []
    for symbol, move in moves.items():
        symbol_row = db.execute("SELECT market,currency FROM symbols WHERE symbol=?", (symbol,)).fetchone()
        positions = db.execute(
            "SELECT * FROM positions WHERE account_id=? AND symbol=?", (aid, symbol)
        ).fetchall()
        if symbol not in model["universe"] or not symbol_row or len(positions) > 1:
            return False
        n = move["qty"]
        pos = positions[0] if positions else None
        if n < 0 and (not pos or pos["available_qty"] < -n):
            return False
        pending.append((symbol, symbol_row, pos, n, Decimal(move["mark"])))
    for symbol, meta, pos, n, mark in pending:
        if not pos:
            db.execute(
                """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                VALUES(?,?,?,?,?,?,?)""",
                (aid, symbol, *meta, n, str(mark), n),
            )
            state["active"][symbol] = {"age": -1, "high": float(mark)}
        elif pos["qty"] + n == 0:
            db.execute("DELETE FROM positions WHERE account_id=? AND symbol=?", (aid, symbol))
            state["active"].pop(symbol, None)
        else:
            cost = Decimal(pos["avg_cost"])
            if n > 0:
                cost = (cost * pos["qty"] + n * mark) / (pos["qty"] + n)
            db.execute(
                "UPDATE positions SET qty=qty+?,available_qty=available_qty+?,avg_cost=? WHERE account_id=? AND symbol=?",
                (n, n, str(cost), aid, symbol),
            )
    db.execute("UPDATE personal_state SET state=? WHERE account_id=? AND binding_id=?", (encode(state), *key))
    ledger.event(aid, current.opens, "shadow", "asset_transfer", moves)
    return True
