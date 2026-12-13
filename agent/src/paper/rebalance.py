"""Convert strategy targets to exchange-sized orders using the opening portfolio."""

from decimal import Decimal
import json
from uuid import uuid4

from backtest.engines.base import fit_basket, within_rebalance_band
from backtest.engines.china_a import _order_grid

from .corporate import reference_close
from .fees import calculate, decimal
from .fill import HK_DEFAULT_LOT, decide
from .ledger import encode, timestamp
from .prices import instrument_from_row, previous_close


def _round(item, qty, lots):
    if item.market == "cn_a":
        minimum, step = _order_grid(item.symbol)
    elif item.market == "hk":
        minimum = step = lots.get(item.symbol, HK_DEFAULT_LOT)
    else:
        minimum = step = 1
    return int(qty // step) * step if qty >= minimum else 0


def enqueue(ledger, account, current, data, target):
    """Stage a single atomic basket before the normal paper fill loop.

    Args:
        ledger: Store inside a settlement transaction.
        account: Frozen account row.
        current: Execution session.
        data: Dated raw bars.
        target: Previously committed strategy decision.

    Returns:
        A pending reason when execution needs more data, otherwise None.
    """
    db = ledger.connection
    aid = account["id"]
    stamp = timestamp(current.opens)
    key = [aid, "basket", account["binding_id"] + ":" + current.day.isoformat()]
    if db.execute("SELECT 1 FROM requests WHERE account_id=? AND kind=? AND request_id=?", key).fetchone():
        return None
    config = json.loads(account["strategy_config"])
    lots = json.loads(account["hk_lot_sizes"])
    payload = json.loads(target["targets"])
    if "orders" in payload:
        from .fill import size_allowed

        for index, row in enumerate(payload["orders"]):
            symbol, side, qty = row["symbol"], row["side"], row["qty"]
            item = instrument_from_row(
                db.execute("SELECT * FROM symbols WHERE symbol=?", (symbol,)).fetchone()
            )
            held = db.execute(
                "SELECT COALESCE(sum(qty),0) FROM positions WHERE account_id=? AND symbol=?", (aid, symbol)
            ).fetchone()[0]
            if not size_allowed(item, side, qty, held, lots.get(symbol, HK_DEFAULT_LOT)):
                raise ValueError("invalid_strategy_order_size")
            limit = row["limit"]
            db.execute(
                """INSERT INTO orders(fee_params,id,account_id,client_order_id,request_hash,symbol,side,qty,
                       type,limit_price,submitted_at,next_fill_instant,session_date,phase,commitment_utc,status,source,note)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,'open','strategy',?)""",
                (
                    target["fee_params"],
                    uuid4().hex,
                    aid,
                    key[-1] + ":" + str(index),
                    encode(row),
                    symbol,
                    side,
                    qty,
                    "limit" if limit is not None else "market",
                    limit,
                    target["computed_at_utc"],
                    stamp,
                    current.day.isoformat(),
                    timestamp(current.commitment),
                    row["reason"],
                ),
            )
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (*key, target["version_sha256"], stamp))
        return None
    weights = payload["weights"]
    fees = json.loads(target["fee_params"])
    held = {
        r["symbol"]: r["qty"]
        for r in db.execute(
            "SELECT symbol,sum(qty) qty FROM positions WHERE account_id=? GROUP BY symbol", (aid,)
        )
    }
    cash = ledger.cash(aid, account["base_currency"])
    equity = cash
    items = {}
    for symbol in sorted(set(held) | set(weights)):
        item = instrument_from_row(db.execute("SELECT * FROM symbols WHERE symbol=?", (symbol,)).fetchone())
        series = data[symbol]
        bar = series.get(current.day)
        prior = previous_close(series, current.day)
        if bar is None:
            if symbol in held and not prior:
                return "missing_mark"
            if prior:
                equity += held.get(symbol, 0) * prior.close
            continue
        equity += held.get(symbol, 0) * bar.open
        items[symbol] = item, bar, prior
    buys, sells, blocked = {}, {}, {}
    tolerance = decimal(config.get("rebalance_tolerance", 0))
    for symbol, (item, bar, prior) in items.items():
        weight = decimal(weights.get(symbol, 0))
        before = held.get(symbol, 0)
        if weight > 0 and before and config.get("position_adjustment", "hold") == "hold":
            continue
        desired = _round(item, equity * weight / bar.open, lots)
        if weight > 0 and not before and not desired and account["strategy_interface"] == "personal":
            minimum = (
                lots[symbol]
                if item.market == "hk"
                else _order_grid(symbol)[0]
                if item.market == "cn_a"
                else 1
            )
            ledger.event(
                aid,
                current.opens,
                "strategy",
                "below_minimum",
                {
                    "symbol": symbol,
                    "day": current.day.isoformat(),
                    "budget": str(equity * weight),
                    "minimum": str(minimum * bar.open),
                },
            )
        if before == desired or within_rebalance_band(before, desired, tolerance):
            continue
        side = "buy" if desired > before else "sell"
        qty = abs(desired - before)
        if desired:
            qty = _round(item, qty, lots)
        if not qty:
            continue
        decision = decide(
            item,
            side,
            "open",
            None,
            bar,
            prior,
            reference_close=reference_close(db, symbol, current.day, prior),
        )
        if decision.reason == "not_ready":
            return "not_ready"
        if decision.reason:
            blocked[symbol] = (side, qty)
        elif side == "sell":
            sells[symbol] = qty
            cash += (
                qty * bar.open
                - calculate(fees, item.market, current.day, side, qty, bar.open, is_etf=item.is_etf).total
            )
        else:
            buys[symbol] = qty

    def fits(basket):
        total = Decimal(0)
        for symbol, qty in basket.items():
            item, bar, _ = items[symbol]
            total += (
                qty * bar.open
                + calculate(fees, item.market, current.day, "buy", qty, bar.open, is_etf=item.is_etf).total
            )
        return total <= cash

    if not fits(buys):

        def scale(fraction):
            return {
                s: n for s, qty in buys.items() if (n := _round(items[s][0], qty * decimal(fraction), lots))
            }

        fitted = fit_basket(scale, fits) or {}
        ledger.event(aid, current.opens, "strategy", "scaled_for_cash", {"planned": buys, "fitted": fitted})
        buys = fitted
    orders = {
        **blocked,
        **{s: ("sell", q) for s, q in sells.items()},
        **{s: ("buy", q) for s, q in buys.items()},
    }
    for symbol, (side, qty) in orders.items():
        db.execute(
            """INSERT INTO orders(fee_params,id,account_id,client_order_id,request_hash,symbol,side,qty,
                      type,submitted_at,next_fill_instant,session_date,phase,commitment_utc,status,source)
                      VALUES (?,?,?,?,?,?,?,?,'market',?,?,?,'open',?,'open','strategy')""",
            (
                target["fee_params"],
                uuid4().hex,
                aid,
                key[-1] + ":" + symbol,
                encode([symbol, side, qty]),
                symbol,
                side,
                qty,
                target["computed_at_utc"],
                stamp,
                current.day.isoformat(),
                timestamp(current.commitment),
            ),
        )
    db.execute("INSERT INTO requests VALUES (?,?,?,?,?)", (*key, target["version_sha256"], stamp))
    return None
