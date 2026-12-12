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


def yahoo_history(symbol, market, start, end, now):
    """Recover native share units from the chart's split-adjusted quotes.

    Args:
        symbol: Canonical stock code.
        market: Paper venue.
        start: First requested session.
        end: Last settled session.
        now: Observation time, including splits after the requested period.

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
        if dividend:
            ccy = action["currency"]
            ledger.set_cash(aid, ccy, ledger.cash(aid, ccy) + money(dividend))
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
        ledger.event(aid, current.opens, "corporate", "ex_date", detail)
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (*key, encode(detail), symbol))
        changed = True
    return changed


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
