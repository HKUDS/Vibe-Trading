"""Build a read-only portfolio view of a specific local Paper account."""

from contextlib import closing
from datetime import UTC, date, datetime
import hashlib
import json
import sqlite3

from pydantic import AwareDatetime, Field
from src.config.paths import get_runtime_root
from src.paper.calendar import session
from src.paper.corporate import receivables
from src.paper.fees import decimal
from src.paper.fx import _rates
from src.paper.ledger import Ledger, closing_balance, encode, pending_dates
from .normalization import value_position, wire_number
from .review_market import Evidence, Price, Text


class Marks(Evidence):
    at: AwareDatetime = Field(description="Valuation instant with timezone, at or after account creation, "
                               "the latest confirmed close and fill, and no later than now. "
                               "A historical quote date is not the current account valuation instant.")
    source: Text = Field(description="Origin of supplied prices, including their actual quote date and "
                                     "whether this is a manual scenario valuation.")
    prices: dict[Text, Price] = Field(max_length=500, description="Dictionary mapping every current "
                                     "holding symbol to a positive numeric price, e.g. symbol:number. "
                                     "Do not send an array of quote rows.")
    rates: dict[Text, Price] = Field(default_factory=dict, max_length=3)


def capture(account_id, marks):
    """Value current lots at their matched close or an explicit user quote set.

    Args:
        account_id: Identifier from the local Paper account list.
        marks: Optional explicit same-time quotes for the entire current account.

    Returns:
        A transient portfolio and content fingerprint. No broker registration or write.
    """
    from .service import PortfolioService

    path = get_runtime_root() / "paper" / "paper.db"
    if not path.is_file():
        raise ValueError("select an existing Paper account")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        Ledger(db, readonly=True)
        aid = account_id
        account = db.execute("SELECT * FROM accounts WHERE id=? AND hidden=0", (aid,)).fetchone()
        if not account:
            raise ValueError("select a visible local Paper account")
        balance = {
            c: decimal(v)
            for c, v in db.execute("SELECT currency,amount FROM cash_balances WHERE account_id=?", (aid,))
            if decimal(v)
        }
        rows = list(
            db.execute(
                """SELECT p.*,s.is_etf FROM positions p LEFT JOIN symbols s USING(symbol)
                                WHERE p.account_id=? ORDER BY p.symbol""",
                (aid,),
            )
        )
        codes = {r["symbol"] for r in rows}
        currency = account["base_currency"]
        units = {currency, *balance, *(r["currency"] for r in rows)}
        if (
            pending_dates(db, aid)
            or receivables(db, aid)
            or db.execute("SELECT 1 FROM fx_orders WHERE account_id=? AND status='pending'", (aid,)).fetchone()
            or db.execute(
                "SELECT 1 FROM orders WHERE account_id=? AND status IN ('open','cancel_pending')", (aid,)
            ).fetchone()
        ):
            raise ValueError("review only reconciled Paper balances without pending orders, FX or unpaid credits")
        last = db.execute(
            """SELECT n.*,h.marks closing_marks FROM nav n LEFT JOIN nav_holdings h
                           USING(account_id,date) WHERE n.account_id=? ORDER BY date DESC LIMIT 1""",
            (aid,),
        ).fetchone()
        closes = []
        if last:
            as_of = date.fromisoformat(last["date"])
            markets = {r["market"] for r in rows}
            markets.update(
                r[0]
                for r in db.execute(
                    """SELECT DISTINCT s.market FROM orders o JOIN symbols s USING(symbol)
                   WHERE o.account_id=? AND o.session_date<=?""",
                    (aid, last["date"]),
                )
            )
            closes = [s.closes for m in markets if (s := session(m, as_of))]
        if marks:
            at, prices, source = marks.at, marks.prices, marks.source
            if (
                set(prices) != codes
                or at > datetime.now(UTC)
                or (closes and at < max(closes))
                or (last and not closes and at.date() < as_of)
                or at < datetime.fromisoformat(account["created_at"])
                or db.execute(
                    "SELECT 1 FROM fills WHERE account_id=? AND fill_instant>?",
                    (aid, at.astimezone(UTC).isoformat(timespec="microseconds")),
                ).fetchone()
            ):
                last_fill = db.execute("SELECT MAX(fill_instant) FROM fills WHERE account_id=?", (aid,)).fetchone()[0]
                dates = [datetime.fromisoformat(account["created_at"]), *closes]
                if last_fill:
                    dates.append(datetime.fromisoformat(last_fill))
                raise ValueError("provide dated Paper marks for every current holding after the last fill; "
                                 f"paper_marks.at must be timezone-aware, >= {max(dates).isoformat()} and <= now. "
                                 f"paper_marks.prices must be a dictionary with exactly {sorted(codes)}. "
                                 "Label historical quote dates separately in source; do not move current lots "
                                 "back to a historical account state.")
        elif last and last["closing_marks"] and not last["provisional"]:
            closing_balance(last, base=currency, exact_marks=True)
            lots = json.loads(last["closing_marks"])
            if _units(lots) != _units(rows):
                raise ValueError("current lots differ from the confirmed close. Supply paper_marks")
            fx = json.loads(last["fx"])
            if balance != {k: decimal(v) for k, v in fx.get("cash", {}).items() if decimal(v)}:
                raise ValueError("current cash differs from the confirmed close. Supply paper_marks")
            prices = {r["symbol"]: r["close"] for r in lots}
            if not closes:
                raise ValueError("unknown Paper close time. Supply dated paper_marks")
            at = max(closes)
            source = "paper_close"
        elif not codes and not last:
            at = datetime.fromisoformat(account["created_at"])
            prices = {}
            source = "paper_opening"
        else:
            raise ValueError("Paper close unavailable. Supply paper_marks.at, source and prices, never cost basis. "
                             "Use portfolio_summary(review={fields:paper_marks}) to read the input shape. "
                             f"Current holding symbols are {sorted(codes)}. Account created at "
                             f"{account['created_at']}; use a current valuation instant and label the actual "
                             "quote date separately in source.")
        if marks and marks.rates:
            rates = {"USD": decimal(1), **{k: decimal(v) for k, v in marks.rates.items()}}
            if rates["USD"] != 1 or set(rates) - {"USD", "HKD", "CNY"}:
                raise ValueError("use currency units per USD")
            fx_day = at.isoformat()
        else:
            fx_day, rates = _rates(db, units, at)
        if not rates or units - set(rates):
            raise ValueError("supply same-date paper_marks.rates in currency units per USD")
        cash = wire_number(sum((v / rates[c] for c, v in balance.items()), decimal(0)))
        positions = [
            value_position(
                dict(
                    symbol=r["symbol"],
                    market=r["symbol"].rsplit(".", 1)[-1],
                    source_id=aid,
                    broker="local_paper",
                    currency=r["currency"],
                    price_as_of=at.isoformat(),
                    market_price=float(prices[r["symbol"]]),
                    quantity=r["qty"],
                    asset_type="etf" if r["is_etf"] else "stock",
                ),
                rates=rates,
                include_cny="CNY" in rates,
            )
            for r in rows
        ]
        total = wire_number(decimal(cash) + sum(decimal(p["market_value_usd"]) for p in positions))
        stamp = at.isoformat()
        identity = [aid, account["ledger_seq"], stamp, source, balance, positions, rates, fx_day]
        pin = "paper-" + hashlib.sha256(encode(identity).encode()).hexdigest()
        holdings = PortfolioService._combine_holdings(positions)
        if "CNY" not in rates:
            for h in holdings:
                h.pop("market_value_cny", None)
        return dict(
            snapshot_id=pin,
            created_at=stamp,
            complete=True,
            positions=positions,
            combined_holdings=holdings,
            display_currency="USD",
            valuation=dict(cash_usd=cash),
            totals=dict(usd=total, display=total),
            fx=dict(
                rates={k: float(v) for k, v in rates.items()},
                stale=False,
                as_of=fx_day or stamp,
                source=source if marks and marks.rates else "paper",
            ),
            accounts=[
                dict(
                    source_id=aid,
                    label=account["label"],
                    broker="local_paper",
                    environment="paper",
                    status="ok",
                    read_origin=source,
                    total_usd=total,
                    cash_usd=cash,
                    last_success_at=stamp,
                )
            ],
        )


def _units(rows):
    from collections import Counter

    units = Counter()
    for row in rows:
        units[row["symbol"]] += row["qty"]
    return units
