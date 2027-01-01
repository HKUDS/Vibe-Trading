"""Forward-only manual FX orders and closed-bar translation of simulated balances."""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from backtest.loaders.base import source_deadline
from backtest.loaders import yahoo_client

from .fees import decimal, money
from .ledger import timestamp, encode, fx_window


def submit(ledger, account, req, now):
    """Queue a non-cancellable conversion against a future completed quote.

    Args:
        ledger: Local simulation store.
        account: Manual account.
        req: Explicit currency pair and size.
        now: Server time.

    Returns:
        Order identifier and status.

    Raises:
        ValueError: Invalid pair, conflicting request or unavailable funds.
    """
    aid = account["id"]
    source, target = req.from_ccy, req.to_ccy
    if source == target or req.cash <= 0:
        raise ValueError("invalid_conversion")
    key = aid, "fx", req.request_id
    digest = encode([source, target, req.cash])
    with ledger.transaction() as db:
        prior = db.execute(
            "SELECT * FROM requests WHERE account_id=? AND kind=? AND request_id=?", key
        ).fetchone()
        if prior:
            if prior["request_hash"] != digest:
                raise ValueError("request_id_conflict")
            return dict(
                db.execute("SELECT id,status FROM fx_orders WHERE id=?", (prior["result_ref"],)).fetchone()
            )
        if ledger.account(aid)["mode"] != "manual":
            raise ValueError("manual_account_required")
        if db.execute(
            "SELECT 1 FROM orders WHERE account_id=? AND status IN ('open','cancel_pending')", (aid,)
        ).fetchone():
            raise ValueError("settle_or_cancel_orders_first")
        if spendable(ledger, aid, source) < req.cash:
            raise ValueError("insufficient_cash")
        oid = uuid4().hex
        db.execute(
            """INSERT INTO fx_orders(id,account_id,from_ccy,to_ccy,from_amount,trigger_instant,status)
                      VALUES(?,?,?,?,?,?,'pending')""",
            (oid, aid, source, target, str(req.cash), timestamp(now)),
        )
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (*key, digest, oid))
        ledger.event(
            aid, now, "fx", "fx_pending", {"id": oid, "from": source, "to": target, "amount": req.cash}
        )
        ledger.bump(aid)
        return {"id": oid, "status": "pending"}


def spendable(ledger, aid, currency):
    """Return unreserved funds.

    Args:
        ledger: Paper ledger.
        aid: Account.
        currency: Quote currency.

    Returns:
        Balance after pending conversions.
    """
    return ledger.cash(aid, currency) - sum(
        Decimal(r[0])
        for r in ledger.connection.execute(
            "SELECT from_amount FROM fx_orders WHERE account_id=? AND from_ccy=? AND status='pending'",
            (aid, currency),
        )
    )


def refresh(ledger, account, now, deadline):
    """Fetch common USD legs outside the booking transaction.

    Args:
        ledger: Simulation store.
        account: Current account.
        now: Latest safe observation.
        deadline: Market data deadline.
    """
    db = ledger.connection
    aid, base = account["id"], account["base_currency"]
    currencies = {r[0] for r in db.execute(
        """SELECT currency FROM cash_balances WHERE account_id=?
           UNION SELECT currency FROM positions WHERE account_id=?
           UNION SELECT currency FROM dividend_receivables WHERE account_id=?""", (aid, aid, aid)
    )}
    for row in db.execute(
        "SELECT from_ccy,to_ccy FROM fx_orders WHERE account_id=? AND status='pending'", (aid,)
    ):
        currencies.update(row)
    if not currencies - {base}:
        return
    start = datetime.fromisoformat(account["cursor_utc"]) - timedelta(days=10)
    load_rates(ledger, currencies | {base}, start, now, deadline)


def load_rates(ledger, currencies, start, now, deadline):
    """Fetch completed USD crosses into the shared settlement ledger.

    Args:
        ledger: Paper storage.
        currencies: Local denominations including reporting currency.
        start: Earliest required observation, including lookback.
        now: As-of timestamp.
        deadline: Retrieval deadline.
    """
    db = ledger.connection
    _, last = fx_window(now.date())
    for ccy in sorted(set(currencies) - {"USD"}):
        existing = db.execute("SELECT min(day),max(day) FROM fx_rates WHERE currency=?", (ccy,)).fetchone()
        if (
            existing[0]
            and existing[0] <= (start.date() + timedelta(days=5)).isoformat()
            and existing[1] >= last.isoformat()
        ):
            continue
        token = source_deadline.set(deadline)
        try:
            meta = {}
            # The start day's bar is stamped at local midnight, which can be the
            # previous UTC day; request a day more and clip by local date below.
            rows, unit = yahoo_client.get_chart(
                "USD" + ccy + "=X",
                period1=int((start - timedelta(days=1)).timestamp()),
                period2=int(now.timestamp()),
                meta_out=meta,
            )
            if unit != ccy:
                continue
            zone = ZoneInfo(meta.get("exchange_timezone") or "UTC")
            with ledger.transaction():
                for row in rows:
                    day = datetime.fromtimestamp(row["trade_date"], zone).date()
                    rate = decimal(row["close"])
                    if start.date() <= day <= last and rate > 0:
                        db.execute(
                            "INSERT OR IGNORE INTO fx_rates VALUES(?,?,?)", (ccy, day.isoformat(), str(rate))
                        )
        except (ValueError, RuntimeError, OSError):
            continue
        finally:
            source_deadline.reset(token)


def _rates(db, currencies, instant, after=None):
    legs = sorted(set(currencies) - {"USD"})
    if not legs:
        return None, {"USD": Decimal(1)}
    first, last = fx_window(instant.date())
    if after:
        first = after.date()
    by_day = {}
    for ccy, day, rate in db.execute(
        "SELECT * FROM fx_rates WHERE day BETWEEN ? AND ?", (first.isoformat(), last.isoformat())
    ):
        if ccy in legs:
            by_day.setdefault(day, {"USD": Decimal(1)})[ccy] = Decimal(rate)
    common = [day for day, rates in by_day.items() if len(rates) == len(legs) + 1]
    if not common:
        return None, None
    day = min(common) if after else max(common)
    return day, by_day[day]


def apply_due(ledger, aid, instant):
    """Book each reserved order once, using only a post-trigger quote.

    Args:
        ledger: Transactional ledger.
        aid: Account.
        instant: Current point on the settlement timeline.

    Returns:
        Whether funds changed.
    """
    db = ledger.connection
    changed = False
    for row in db.execute(
        "SELECT * FROM fx_orders WHERE account_id=? AND status='pending'", (aid,)
    ).fetchall():
        source, target = row["from_ccy"], row["to_ccy"]
        day, rates = _rates(db, [source, target], instant, datetime.fromisoformat(row["trigger_instant"]))
        if not rates:
            continue
        amount = Decimal(row["from_amount"])
        rate = rates[target] / rates[source]
        bought = money(amount * rate)
        if bought <= 0 or ledger.cash(aid, source) < amount:
            raise ValueError("invalid_fx_balance")
        ledger.set_cash(aid, source, ledger.cash(aid, source) - amount)
        ledger.set_cash(aid, target, ledger.cash(aid, target) + bought)
        db.execute(
            """UPDATE fx_orders SET status='filled',to_amount=?,rate=?,rate_bar_label=?,rate_source='yahoo'
                      WHERE id=?""",
            (str(bought), str(rate), day, row["id"]),
        )
        ledger.event(
            aid, instant, "fx", "fx_filled", {"id": row["id"], "day": day, "rate": rate, "amount": bought}
        )
        changed = True
    return changed


def translation(db, aid, base, positions, instant):
    """Translate cash and holdings to the reporting currency.

    Args:
        db: Simulation connection.
        aid: Account.
        base: Base currency.
        positions: Mutable pending mark snapshots.
        instant: Valuation time.

    Returns:
        Converted cash and frozen rates or None when unavailable.
    """
    cash = {
        r[0]: Decimal(r[1])
        for r in db.execute("SELECT currency,amount FROM cash_balances WHERE account_id=?", (aid,))
        if Decimal(r[1])
    }
    reserved = {}
    for code, amount in db.execute(
        """SELECT from_ccy,from_amount FROM fx_orders
           WHERE account_id=? AND status='pending' AND trigger_instant<=?""",
        (aid, timestamp(instant)),
    ):
        reserved[code] = reserved.get(code, Decimal(0)) + Decimal(amount)
    from .corporate import receivables

    unpaid = receivables(db, aid)
    evidence = {"cash": cash, "reserved_fx": reserved}
    if unpaid:
        evidence.update(dividend_receivables=unpaid, dividend_receivable_base=unpaid.get(base, 0))
    currencies = set(cash) | set(unpaid) | {p["currency"] for p in positions} | {base}
    if len(currencies) == 1:
        return cash.get(base, Decimal(0)), {**evidence, "rates": {base: Decimal(1)}}
    day, rates = _rates(db, currencies, instant)
    if not rates:
        return None
    factors = {c: rates[base] / rates[c] for c in currencies}
    if unpaid:
        evidence["dividend_receivable_base"] = money(sum(amount * factors[c] for c, amount in unpaid.items()))
    for p in positions:
        p["conversion"] = str(factors[p["currency"]])
    return money(sum((v * factors[c] for c, v in cash.items()), Decimal(0))), {**evidence, "day": day, "rates": factors}
