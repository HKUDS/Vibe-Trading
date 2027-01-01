"""Convert strategy targets to exchange-sized orders using the opening portfolio."""

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

from src.research_lab.provenance import evidence_json

from backtest.engines.base import fit_basket, target_exposure, within_rebalance_band
from backtest.engines.china_a import _order_grid

from .corporate import receivables, reference_close
from .fees import calculate, decimal
from .matching.execution import cash_after_fill
from .fill import HK_DEFAULT_LOT, decide
from .ledger import encode, timestamp
from .prices import instrument_from_row, previous_close


def _round(item, qty, lots, *, multiple=1):
    from math import lcm

    if item.market == "cn_a":
        minimum, step = _order_grid(item.symbol)
    elif item.market == "hk":
        minimum = step = lots.get(item.symbol, HK_DEFAULT_LOT)
    else:
        minimum = step = 1
    step = lcm(step, multiple)
    return int(qty // step) * step if qty >= minimum else 0


def _prior_volume(db, series, symbol, day, history, window):
    # Signals know terms through yesterday. At the open, size in today's shares
    # including any split effective this morning, without using today's volume.
    if len(history) != window:
        return Decimal(0)
    volumes = {d.isoformat(): series[d].volume for d in history}
    for ex, ratio in db.execute(
        "SELECT ex_date,ratio FROM corporate_events WHERE symbol=? AND ex_date>? AND ex_date<=? ORDER BY ex_date",
        (symbol, history[0].isoformat(), day.isoformat()),
    ):
        for key in volumes:
            if key < ex:
                volumes[key] *= decimal(ratio)
    return sum(volumes.values()) / window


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
    receipt = db.execute(
        "SELECT request_hash,result_ref FROM requests WHERE account_id=? AND kind=? AND request_id=?", key
    ).fetchone()
    if receipt is not None:
        if tuple(receipt) != (target["version_sha256"], stamp):
            raise ValueError("strategy_digest_mismatch")
        return None
    config = evidence_json(account["strategy_config"])
    lots = evidence_json(account["hk_lot_sizes"])
    payload = evidence_json(target["targets"])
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
    fees = evidence_json(target["fee_params"])
    policy = config.get("cash_execution")
    if policy:
        fees["execution_cost_multiplier"] = config.get("execution_cost_multiplier", 1)
        if not weights:
            raise ValueError("Missing daily portfolio targets")
        prior_days = [d for s in weights for d in data[s] if d < current.day]
        if prior_days:
            prior_day = max(prior_days)
            cadence = policy["rebalance"]
            if (cadence == "monthly" and prior_day.month == current.day.month and prior_day.year == current.day.year
                or cadence == "weekly" and prior_day.isocalendar()[:2] == current.day.isocalendar()[:2]):
                return None
    held = {
        r["symbol"]: r["qty"]
        for r in db.execute(
            "SELECT symbol,sum(qty) qty FROM positions WHERE account_id=? GROUP BY symbol", (aid,)
        )
    }
    cash = ledger.cash(aid, account["base_currency"])
    equity = cash + receivables(db, aid).get(account["base_currency"], 0)
    items = {}
    for symbol in sorted(set(held) | set(weights)):
        retirement = config.get("alpha_portfolio", {}).get("retired", {}).get(symbol)
        if retirement and current.day.isoformat() >= retirement:
            continue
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
    # A cross-market replay sets a target allocation separately from settled buying power.
    if "funding_other" in target.keys():
        equity = (target["funding_other"] + equity) * target["funding_weight"]
    buys, sells, blocked = {}, {}, {}
    adv = {}

    def fill_price(symbol, side, qty):
        price = items[symbol][1].open
        if not policy:
            return price
        from src.quantlib.impact import fixed_slippage, linear_impact
        direction = 1 if side == "buy" else -1
        slipped = fixed_slippage(float(price), direction,
                                 policy["slippage_bps"] + config.get("extra_slippage_bps", 0))
        matched = linear_impact(slipped, direction, qty, float(adv[symbol]), policy["impact_coefficient"])
        if matched <= 0:
            raise ValueError("Slippage and impact must leave a positive execution price")
        return decimal(matched)

    tolerance = decimal(config.get("rebalance_tolerance", 0))
    for symbol, (item, bar, prior) in items.items():
        weight = decimal(weights.get(symbol, 0))
        before = held.get(symbol, 0)
        if weight > 0 and before and config.get("position_adjustment", "hold") == "hold":
            continue
        budget = target_exposure(weight, equity, decimal(config.get("leverage", 1)))
        desired = _round(item, budget / bar.open, lots)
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
                    "budget": str(budget),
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
        if policy:
            from .matching.volume_policy import market_cap

            window = policy["adv_window"]
            history = sorted(d for d in data[symbol] if d < current.day)[-window:]
            adv[symbol] = _prior_volume(db, data[symbol], symbol, current.day, history, window)
            cap = market_cap(adv[symbol], policy["max_participation"], 1)
            allowed = qty if qty <= cap else _round(item, cap, lots)
            ledger.event(aid, current.opens, "strategy", "capacity", {
                "day": current.day.isoformat(), "symbol": symbol, "side": side, "requested": qty,
                "allowed": allowed, "adv": str(adv[symbol]), "open": str(bar.open),
            })
            qty = allowed
            if not qty:
                continue
        decision = decide(
            item,
            side,
            "open",
            None,
            replace(bar, open=fill_price(symbol, side, qty)) if policy else bar,
            prior,
            reference_close=reference_close(db, symbol, current.day, prior),
        )
        if decision.reason == "not_ready":
            return "not_ready"
        if decision.reason:
            blocked[symbol] = (side, qty)
        elif side == "sell":
            sells[symbol] = qty
            if "defer_sales" in target.keys() and target["defer_sales"]:
                continue
            price = fill_price(symbol, side, qty)
            fee = calculate(fees, item.market, current.day, side, qty, price, is_etf=item.is_etf)
            cash = cash_after_fill(cash, side, qty, price, fee.total)
        else:
            buys[symbol] = qty

    def fits(basket):
        balance = cash
        for symbol, qty in basket.items():
            item, bar, _ = items[symbol]
            price = fill_price(symbol, "buy", qty)
            fee = calculate(fees, item.market, current.day, "buy", qty, price, is_etf=item.is_etf)
            balance = cash_after_fill(balance, "buy", qty, price, fee.total)
        return balance >= 0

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
        params = target["fee_params"]
        if policy:
            params = encode({**fees, "execution_price": str(fill_price(symbol, side, qty))})
        db.execute(
            """INSERT INTO orders(fee_params,id,account_id,client_order_id,request_hash,symbol,side,qty,
                      type,submitted_at,next_fill_instant,session_date,phase,commitment_utc,status,source)
                      VALUES (?,?,?,?,?,?,?,?,'market',?,?,?,'open',?,'open','strategy')""",
            (
                params,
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
