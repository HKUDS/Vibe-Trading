"""Read-only import of the previous JSON account store into the paper ledger."""

from collections import Counter
from contextlib import closing
from datetime import date, datetime, time, UTC
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from src.tools.paper_trade.state_hash import effective_fee_model

from .calendar import session
from .fees import decimal, money, snapshot
from .fill import RULES_VERSION
from .ledger import Ledger, encode, timestamp
from .prices import normalize

_KEYS = {
    "cn_a": {"stamp_tax_sell": "stamp_tax"},
    "hk": {"stamp_tax_rate": "hk_stamp_tax", "commission_rate": "hk_commission",
           "regulatory_levy_rate": "hk_levy"},
    "us": {},
}


def _symbol(raw, market):
    code = raw.strip().upper()
    if market == "hk" and code.isdigit():
        code += ".HK"
    if market == "cn_a" and code.isdigit() and len(code) == 6:
        code += ".SH" if code.startswith(("5", "6", "9")) else ".SZ"
    try:
        name, venue = normalize(code)
        if venue == market:
            return name
    except ValueError:
        pass
    return "legacy:" + market + ":" + raw


def _close(market, day):
    day = date.fromisoformat(day)
    current = session(market, day)
    return current.closes if current else datetime.combine(day, time.max, tzinfo=UTC)


def _import(ledger, doc, steps, now):
    db = ledger.connection
    aid, market, ccy = doc["id"], doc["market"], doc["currency"]
    fee = {_KEYS[market].get(k, k): v for k, v in effective_fee_model(market, doc.get("fee_model")).items()}
    params = snapshot("legacy_v1", market, fee)
    initial, state = doc["initial_state"], doc["account_state"]
    cursor = _close(market, doc["last_date"]) if doc["last_date"] else now
    db.execute("""INSERT INTO accounts(id,label,base_currency,created_at,legacy_market,cursor_utc,
               initial_state,fee_schedule,fee_overrides,hk_lot_sizes,rules_version)
               VALUES(?,?,?,?,?,?,?,'legacy_v1',?,'{}',?)""",
               (aid, doc["label"], ccy, doc["created_at"], market, timestamp(cursor), encode(initial),
                encode({market: fee}), RULES_VERSION))
    ledger.set_cash(aid, ccy, decimal(state["cash"]))

    def register(raw):
        symbol = _symbol(raw, market)
        db.execute("INSERT OR IGNORE INTO symbols VALUES(?,?,?,NULL,0)", (symbol, market, ccy))
        return symbol

    expected_cash = decimal(initial["cash"])
    expected = Counter()
    for pos in initial["positions"]:
        expected[_symbol(pos["symbol"], market)] += decimal(pos["qty"])
    actual = Counter()
    for pos in state["positions"]:
        raw = pos["symbol"]
        code = register(raw)
        qty = decimal(pos["qty"])
        actual[code] += qty
        if code != raw:
            ledger.event(aid, now, "migration", "legacy_symbol", {"raw": raw, "symbol": code})
        if market == "hk":
            ledger.event(aid, now, "warning", "lot_assumption", {"symbol": code})
        if qty <= 0:
            continue
        db.execute("""INSERT INTO positions(account_id,symbol,legacy_symbol,market,currency,qty,avg_cost,available_qty)
                    VALUES(?,?,?,?,?,?,?,?)""", (aid, code, raw, market, ccy, str(qty), str(pos["avg_cost"]), str(qty)))
    count = 0
    for rev, document in steps:
        step = json.loads(document)
        db.execute("INSERT INTO legacy_steps VALUES(?,?,?)", (aid, rev, document))
        for row in step.get("nav_series", []):
            db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,
                          fx,hindsight,provisional,isolation_level) VALUES(?,?,?,?,?,'{}',1,0,'legacy')""",
                       (aid, row["date"], str(row["nav"]), str(row["cash"]), str(row["position_value"])))
        for fill in step.get("fills", []):
            count += 1
            code = register(fill["symbol"])
            day, side = fill["trade_date"], fill["side"]
            stamp = timestamp(_close(market, day))
            change = decimal(fill["qty"]) * (1 if side == "buy" else -1)
            expected[code] += change
            expected_cash -= change * decimal(fill["price"]) + decimal(fill["fee"])
            order_id = uuid4().hex
            db.execute("""INSERT INTO orders(fee_params,id,account_id,client_order_id,request_hash,symbol,side,qty,
                       type,submitted_at,next_fill_instant,session_date,phase,commitment_utc,status,note,source)
                       VALUES(?,?,?,?,?,?,?,?,'market',?,?,?,'close',?,'filled',?,'migrated')""",
                       (encode(params), order_id, aid, f"legacy:{count}", encode(fill), code, side, fill["qty"],
                        stamp, stamp, day, stamp, fill.get("reason")))
            db.execute("""INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?,?,1)""",
                       (uuid4().hex, order_id, aid, day, stamp, str(fill["price"]), fill["qty"],
                        str(fill["fee"]), "{}", "legacy", RULES_VERSION))
        for field in ("rejected_orders", "warnings", "data_provenance", "skipped_days"):
            for detail in step.get(field, []) or []:
                ledger.event(aid, now, "migration", field, {"revision": rev, "value": detail})
    if money(expected_cash) != money(decimal(state["cash"])) or expected != actual:
        ledger.event(aid, now, "warning", "legacy_reconciliation", {
            "replayed_cash": expected_cash, "recorded_cash": state["cash"],
            "replayed_positions": expected, "recorded_positions": actual,
        })
    ledger.event(aid, now, "migration", "legacy_import", {"revision": doc["revision"], "fills": count})


def migrate(ledger: Ledger, path: Path, now: datetime) -> None:
    """Import each previous account once, without advancing or rewriting its source.

    Args:
        ledger: New paper database.
        path: Original accounts.db, opened in read-only mode.
        now: Migration cutoff and audit time.
    """
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as old, ledger.transaction() as db:
        old.execute("BEGIN")
        for aid, raw in old.execute("SELECT id,document FROM accounts"):
            doc = json.loads(raw)
            key = "legacy:" + aid
            prior = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            if prior:
                if doc["revision"] > int(prior[0]):
                    ledger.event(aid, now, "warning", "legacy_changed", {"revision": doc["revision"]})
                    db.execute("UPDATE meta SET value=? WHERE key=?", (str(doc["revision"]), key))
                continue
            steps = old.execute("SELECT revision,document FROM steps WHERE account_id=? ORDER BY revision", (aid,))
            _import(ledger, doc, steps, now)
            db.execute("INSERT INTO meta VALUES(?,?)", (key, str(doc["revision"])))
