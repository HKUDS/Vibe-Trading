"""Exchange-local stock splits, gross dividends and actual per-account entitlements."""

from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import json
import math

from backtest.loaders import yahoo_client
from .calendar import local_day
from .fees import decimal, money
from .fill import price_tick
from .ledger import encode, timestamp
from .prices import Bar, instrument_from_row


def yahoo_history(symbol, market, start, end, now, pay_dates=None):
    """Recover native share units from the chart's split-adjusted quotes.

    Args:
        symbol: Canonical stock code.
        market: Paper venue.
        start: First requested session.
        end: Last settled session.
        now: Observation time, including splits after the requested period.
        pay_dates: Optional destination for explicitly supplied payment dates.

    Returns:
        Raw bars and dated split/dividend terms.

    Raises:
        ValueError: Ambiguous identity, denomination or event terms.
    """
    metadata = {}
    rows, unit = yahoo_client.get_chart(
        symbol,
        period1=int(datetime.combine(start - timedelta(days=1), time.min, UTC).timestamp()),
        period2=int(now.timestamp()),
        native_quotes=True,
        meta_out=metadata,
    )
    if unit != {"us": "USD", "hk": "HKD"}[market] or metadata["symbol"] != yahoo_client.map_symbol(symbol):
        raise ValueError("instrument_identity_changed")

    def day(ts):
        return local_day(market, datetime.fromtimestamp(ts, UTC))

    events = metadata["events"]
    splits = defaultdict(lambda: Decimal(1))
    for event in events.get("splits", {}).values():
        numerator, denominator = decimal(event["numerator"]), decimal(event["denominator"])
        if min(numerator, denominator) <= 0:
            raise ValueError("invalid_split")
        if event["date"] <= now.timestamp():
            splits[day(event["date"])] *= numerator / denominator

    def adjustment(d):
        return math.prod((r for ex, r in splits.items() if ex > d), start=Decimal(1))

    cash = defaultdict(Decimal)
    for event in events.get("dividends", {}).values():
        d = day(event["date"])
        if event.get("currency", unit) != unit or decimal(event["amount"]) < 0:
            raise ValueError("invalid_dividend")
        cash[d] += decimal(event["amount"]) * adjustment(d)
        if pay_dates is not None and event.get("payDate"):
            paid = day(event["payDate"])
            if paid < d or pay_dates.setdefault(d, paid.isoformat()) != paid.isoformat():
                raise ValueError("invalid_dividend_payment_date")
    actions = {d: (splits[d], cash[d]) for d in set(splits) | set(cash) if start <= d <= end}
    bars = {}
    for row in rows:
        d = day(row["trade_date"])
        if not start <= d <= end or row.get("volume") is None:
            continue
        factor = adjustment(d)
        o, h, low, c = [decimal(row[k]) * factor for k in ("open", "high", "low", "close")]
        volume = decimal(row["volume"]) / factor
        if 0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0:
            bars[d] = Bar(d, o, h, low, c, volume, "yahoo_native")
    return bars, actions


def require_actions(db, config, through, *, since=None):
    """Reconcile effective pinned terms before using native prices.

    Args:
        db: Paper ledger connection.
        config: Bound strategy with known corporate actions.
        through: Last effective session, inclusive.
        since: Optional first session to check.

    Raises:
        ValueError: An effective split or dividend is missing or inconsistent.
    """
    reference = config.get("action_reference")
    if reference:
        # Catch extra local events even when the primary and the bound
        # strategy both omit them. Never read past the effective cutoff.
        start = max(reference["start"], config["start_date"][:10], since.isoformat() if since else "")
        stop = min(reference["end"], through.isoformat())
        expected = {(a["symbol"], a["day"]): a for a in reference["actions"] if start <= a["day"] <= stop}
        symbols = set(reference["codes"])
        for symbol, day, pay in db.execute(
            "SELECT e.symbol,e.ex_date,d.pay_date FROM corporate_events e "
            "LEFT JOIN dividend_dates d USING(symbol,ex_date) WHERE e.ex_date BETWEEN ? AND ?", (start, stop)
        ):
            if symbol not in symbols:
                continue
            row = expected.pop((symbol, day), None)
            if row is None or (pay and row.get("pay_date") and pay != row["pay_date"]):
                raise ValueError(f"corporate_action_mismatch: verify {symbol} on {day} against the reference")
        if expected:
            symbol, day = next(iter(expected))
            raise ValueError(f"corporate_action_mismatch: missing {symbol} on {day} from independent reference")
    for action in config.get("corporate_actions", ()):
        day = action["day"]
        if action["delist"] or day > through.isoformat() or (since and day < since.isoformat()):
            continue
        symbol = action["symbol"]
        row = db.execute(
            "SELECT ratio,cash_per_share FROM corporate_events WHERE symbol=? AND ex_date=?",
            (symbol, day),
        ).fetchone()
        if row is None or (decimal(row[0]), decimal(row[1])) != (decimal(action["ratio"]), decimal(action["cash"])):
            raise ValueError(
                f"corporate_action_mismatch: {symbol} on {day}. Reload native bars and verify split and dividend terms."
            )


def receivables(db, aid):
    """Sum unpaid entitlements without making them spendable.

    Args:
        db: Paper ledger connection.
        aid: Account identifier.

    Returns:
        Amount per native currency.
    """
    amounts = defaultdict(Decimal)
    for unit, amount in db.execute(
        "SELECT currency,amount FROM dividend_receivables WHERE account_id=?", (aid,)
    ):
        amounts[unit] += decimal(amount)
    return dict(amounts)


def _pay_dividends(ledger, aid, current, market):
    db = ledger.connection
    rows = db.execute(
        """SELECT r.* FROM dividend_receivables r LEFT JOIN dividend_dates d USING(symbol,ex_date)
           WHERE r.account_id=? AND r.market=? AND COALESCE(r.pay_date,d.pay_date)<=?
           ORDER BY r.ex_date,r.symbol""", (aid, market, current.day.isoformat())
    ).fetchall()
    for row in rows:
        unit = row["currency"]
        ledger.set_cash(aid, unit, ledger.cash(aid, unit) + decimal(row["amount"]))
        ledger.event(aid, current.opens, "corporate", "dividend_paid",
                     dict(symbol=row["symbol"], ex_date=row["ex_date"], amount=row["amount"], currency=unit))
        db.execute("DELETE FROM dividend_receivables WHERE account_id=? AND symbol=? AND ex_date=?",
                   (aid, row["symbol"], row["ex_date"]))
    return bool(rows)


def apply(ledger, account, current, market, data):
    """Book only the shares held before this opening, once per ex-date.

    Args:
        ledger: Active simulation transaction.
        account: Current account.
        current: Exchange session.
        market: Paper market.
        data: Raw daily bars.

    Returns:
        True when a corporate event was processed.
    """
    db = ledger.connection
    aid = account["id"]
    changed = False
    config = json.loads(account["strategy_config"] or "{}") if account["mode"] == "strategy" else {}
    require_actions(db, config, current.day, since=current.day)
    for row in config.get("corporate_actions", ()):
        if not row["delist"] or row["day"] != current.day.isoformat():
            continue
        symbol = row["symbol"]
        held = db.execute("SELECT sum(qty) FROM positions WHERE account_id=? AND symbol=? AND market=?",
                          (aid, symbol, market)).fetchone()[0]
        if held:
            proceeds = money(held * decimal(row["cash"]))
            ccy = account["base_currency"]
            ledger.set_cash(aid, ccy, ledger.cash(aid, ccy) + proceeds)
            db.execute("DELETE FROM positions WHERE account_id=? AND symbol=?", (aid, symbol))
            ledger.event(aid, current.opens, "corporate", "delist",
                         dict(symbol=symbol, quantity=held, amount=proceeds, price=row["cash"]))
            changed = True
    for action in db.execute(
        """SELECT e.*,s.* FROM corporate_events e JOIN symbols s USING(symbol)
                                WHERE s.market=? AND ex_date=?""",
        (market, current.day.isoformat()),
    ).fetchall():
        symbol = action["symbol"]
        key = aid, "corporate", symbol + ":" + action["ex_date"]
        if db.execute(
            "SELECT 1 FROM requests WHERE account_id=? AND kind=? AND request_id=?", key
        ).fetchone():
            continue
        positions = db.execute(
            "SELECT * FROM positions WHERE account_id=? AND symbol=?", (aid, symbol)
        ).fetchall()
        orders = db.execute(
            """SELECT * FROM orders WHERE account_id=? AND symbol=? AND status IN ('open','cancel_pending')
                             AND submitted_at<?""",
            (aid, symbol, timestamp(current.commitment)),
        ).fetchall()
        if not positions and not orders:
            continue
        ratio, cash = Decimal(action["ratio"]), Decimal(action["cash_per_share"])
        if ratio <= 0 or cash < 0:
            raise ValueError("invalid_corporate_action")
        dividend = Decimal(0)
        for p in positions:
            n = p["qty"] * ratio
            dividend += p["qty"] * cash
            if n != int(n):
                # Fractional cash belongs to the close, never to the opening basket.
                bar = data.get(symbol, {}).get(current.day)
                if not bar:
                    raise ValueError("fractional_close_required")
                db.execute(
                    "INSERT INTO fractional_cash VALUES(?,?,?,?,?)",
                    (
                        aid,
                        symbol,
                        current.day.isoformat(),
                        str(money((n - int(n)) * bar.close)),
                        action["currency"],
                    ),
                )
            where = (aid, symbol, p["lot_gap_date"])
            if int(n):
                sellable = int(p["available_qty"] * ratio)
                restricted = p["restricted_on"]
                release = db.execute(
                    "SELECT release FROM stock_release WHERE symbol=? AND day=?", (symbol, action["ex_date"])
                ).fetchone()
                if release and release[0] > action["ex_date"] and ratio > 1:
                    sellable = p["qty"]
                    restricted = (datetime.fromisoformat(release[0]) - timedelta(days=1)).date().isoformat()
                db.execute(
                    """UPDATE positions SET qty=?,available_qty=?,avg_cost=?,restricted_on=?
                              WHERE account_id=? AND symbol=? AND lot_gap_date=?""",
                    (int(n), sellable, str(Decimal(p["avg_cost"]) / ratio), restricted, *where),
                )
            else:
                db.execute("DELETE FROM positions WHERE account_id=? AND symbol=? AND lot_gap_date=?", where)
        pay_date = None
        if dividend:
            pay_date = next((r["pay_date"] for r in config.get("corporate_actions", ())
                             if r["symbol"] == symbol and r["day"] == action["ex_date"] and r.get("pay_date")), None)
            supplied = db.execute("SELECT pay_date FROM dividend_dates WHERE symbol=? AND ex_date=?",
                                  (symbol, action["ex_date"])).fetchone()
            if supplied:
                if pay_date and pay_date != supplied[0]:
                    raise ValueError("corporate_terms_changed_reconcile_required")
                pay_date = supplied[0]
            db.execute("INSERT INTO dividend_receivables VALUES(?,?,?,?,?,?,?)",
                       (aid, symbol, market, action["currency"], action["ex_date"], str(money(dividend)), pay_date))
        if ratio != 1:
            tick = price_tick(instrument_from_row(action)) or Decimal("0.0001")
            for order in orders:
                qty = int(order["qty"] * ratio)
                limit = order["limit_price"]
                if limit:
                    rounding = ROUND_FLOOR if order["side"] == "buy" else ROUND_CEILING
                    limit = str((Decimal(limit) / ratio / tick).to_integral_value(rounding=rounding) * tick)
                if qty and (limit is None or Decimal(limit) > 0):
                    db.execute("UPDATE orders SET qty=?,limit_price=? WHERE id=?", (qty, limit, order["id"]))
                else:
                    db.execute(
                        "UPDATE orders SET status='expired',reason_code='split_rounding' WHERE id=?",
                        (order["id"],),
                    )
            state = db.execute(
                "SELECT state FROM personal_state WHERE account_id=? AND binding_id=?",
                (aid, account["binding_id"]),
            ).fetchone()
            if state:
                model = json.loads(state[0])
                if symbol in model["active"]:
                    model["active"][symbol]["high"] /= float(ratio)
                    db.execute(
                        "UPDATE personal_state SET state=? WHERE account_id=? AND binding_id=?",
                        (encode(model), aid, account["binding_id"]),
                    )
        detail = {"symbol": symbol, "ratio": ratio, "dividend": money(dividend), "source": action["source"]}
        if dividend:
            detail.update(pay_date=pay_date, receivable=money(dividend))
        ledger.event(aid, current.opens, "corporate", "ex_date", detail)
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (*key, encode(detail), symbol))
        changed = True
    return _pay_dividends(ledger, aid, current, market) or changed


def pay_fractions(ledger, aid, current, market):
    """Settle fractional stock cash at the local close.

    Args:
        ledger: Ledger transaction.
        aid: Simulated account.
        current: Local session.
        market: Market at close.
    """
    db = ledger.connection
    key = aid, current.day.isoformat(), market
    for row in db.execute(
        """SELECT f.rowid,f.* FROM fractional_cash f JOIN symbols s USING(symbol)
                             WHERE account_id=? AND day=? AND s.market=?""",
        key,
    ).fetchall():
        ccy = row["currency"]
        ledger.set_cash(aid, ccy, ledger.cash(aid, ccy) + Decimal(row["amount"]))
        ledger.event(aid, current.closes, "corporate", "fractional_cash", dict(row))
        db.execute("DELETE FROM fractional_cash WHERE rowid=?", (row["rowid"],))


def china_events(symbols, start, end, deadline):
    """Read exchange terms by ex-year under the shared BaoStock session lock.

    Args:
        symbols: Shanghai or Shenzhen stocks and ETFs.
        start: Inclusive beginning of period.
        end: Last eligible day.
        deadline: Monotonic source budget.

    Returns:
        Tuples of symbol, ex-date, multiplier, cash per share and stock release.
    """
    import baostock
    from datetime import date
    from time import monotonic
    from backtest.loaders.baostock_loader import _baostock_socket_guard, _read_timeout

    timeout = _read_timeout()
    if deadline is not None:
        timeout = min(deadline - monotonic(), timeout)
    if timeout <= 0:
        raise TimeoutError
    rows = []
    with _baostock_socket_guard(timeout) as acquired:
        if not acquired or baostock.login().error_code != "0":
            raise ConnectionError
        try:
            for symbol in symbols:
                digits, venue = symbol.split(".")
                for year in range(start.year, end.year + 1):
                    if deadline is not None and monotonic() >= deadline:
                        raise TimeoutError
                    result = baostock.query_dividend_data(
                        code=venue.lower() + "." + digits, year=str(year), yearType="operate"
                    )
                    while result.error_code == "0" and result.next():
                        event = dict(zip(result.fields, result.get_row_data(), strict=True))
                        if not event.get("dividOperateDate"):
                            continue
                        day = date.fromisoformat(event["dividOperateDate"])
                        if not start <= day <= end:
                            continue
                        ratio = (
                            1
                            + decimal(event["dividStocksPs"] or 0)
                            + decimal(event["dividReserveToStockPs"] or 0)
                        )
                        cash = decimal(event["dividCashPsBeforeTax"] or event["dividCashPsAfterTax"] or 0)
                        release = event.get("dividStockMarketDate") or day.isoformat()
                        rows.append(
                            (symbol, day.isoformat(), str(ratio), str(cash), date.fromisoformat(release))
                        )
                    if result.error_code != "0":
                        raise ConnectionError
        finally:
            baostock.logout()
    return rows


def reference_close(db, symbol, day, prior):
    """Compute the ex-date limit reference from verified terms.

    Args:
        db: Current ledger connection.
        symbol: Normalized instrument.
        day: Trade session.
        prior: Previous raw bar, if available.

    Returns:
        Adjusted close, or None for normal prior-close handling.
    """
    if not prior:
        return None
    terms = db.execute(
        "SELECT ratio,cash_per_share FROM corporate_events WHERE symbol=? AND ex_date=?",
        (symbol, day.isoformat()),
    ).fetchone()
    if terms:
        return (prior.close - Decimal(terms["cash_per_share"])) / Decimal(terms["ratio"])
    return None
