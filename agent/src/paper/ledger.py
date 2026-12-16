"""SQLite persistence for the paper ledger, with caller-owned storage."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
from time import monotonic, sleep
from uuid import uuid4

from src.notifications.contracts import JOURNAL
from src.research_lab.provenance import evidence_json

from .calendar import utc
from .fees import decimal, money, snapshot

_SCHEMA_VERSION = "1"
_SCHEMA = JOURNAL + """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, base_currency TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'manual', hidden INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, legacy_market TEXT, isolation_level TEXT,
    cursor_utc TEXT NOT NULL, initial_state TEXT NOT NULL,
    fee_schedule TEXT NOT NULL, fee_overrides TEXT NOT NULL, hk_lot_sizes TEXT NOT NULL,
    benchmark TEXT, binding_id TEXT, strategy_path TEXT, strategy_interface TEXT,
    strategy_config TEXT, ledger_seq INTEGER NOT NULL DEFAULT 0, rules_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_diagnostics (
    id INTEGER PRIMARY KEY, instant TEXT NOT NULL, reason TEXT NOT NULL, accounts INTEGER NOT NULL, tokens INTEGER
);
CREATE TABLE IF NOT EXISTS tracking_defaults(account_id TEXT PRIMARY KEY REFERENCES accounts(id), enabled INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS daily_reports (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id), report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS legacy_steps (
    account_id TEXT NOT NULL REFERENCES accounts(id), revision INTEGER NOT NULL,
    document TEXT NOT NULL, PRIMARY KEY (account_id,revision)
);
CREATE TABLE IF NOT EXISTS strategy_versions (
    account_id TEXT NOT NULL REFERENCES accounts(id), binding_id TEXT NOT NULL,
    sha256 TEXT NOT NULL, source TEXT NOT NULL, effective_from_utc TEXT NOT NULL,
    stored_at_utc TEXT NOT NULL, PRIMARY KEY (account_id, binding_id, effective_from_utc)
);
CREATE TABLE IF NOT EXISTS shadow_links (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id), source_id TEXT NOT NULL,
    version TEXT NOT NULL, anchor TEXT NOT NULL, opened TEXT NOT NULL, last_source TEXT NOT NULL,
    ended TEXT, boundary TEXT
);
CREATE TABLE IF NOT EXISTS shadow_flows (
    account_id TEXT REFERENCES accounts(id), day TEXT, amount TEXT NOT NULL, applied INTEGER DEFAULT 0,
    PRIMARY KEY(account_id,day)
);
CREATE TABLE IF NOT EXISTS shadow_assets (
    account_id TEXT REFERENCES accounts(id), day TEXT, cash TEXT NOT NULL, moves TEXT NOT NULL,
    PRIMARY KEY(account_id,day)
);
CREATE TABLE IF NOT EXISTS personal_state (
    account_id TEXT NOT NULL REFERENCES accounts(id), binding_id TEXT NOT NULL,
    state TEXT NOT NULL, PRIMARY KEY(account_id,binding_id)
);
CREATE TABLE IF NOT EXISTS strategy_targets (
    account_id TEXT NOT NULL REFERENCES accounts(id), binding_id TEXT NOT NULL,
    version_sha256 TEXT NOT NULL, session_date TEXT NOT NULL, targets TEXT NOT NULL,
    computed_at_utc TEXT NOT NULL, fee_params TEXT NOT NULL,
    PRIMARY KEY (account_id, binding_id, session_date)
);
CREATE TABLE IF NOT EXISTS bars (
    symbol TEXT NOT NULL, date TEXT NOT NULL, open TEXT NOT NULL, high TEXT NOT NULL,
    low TEXT NOT NULL, close TEXT NOT NULL, volume TEXT NOT NULL, source TEXT NOT NULL,
    fetched_at TEXT NOT NULL, PRIMARY KEY (symbol, date)
);
CREATE TABLE IF NOT EXISTS cash_balances (
    account_id TEXT NOT NULL REFERENCES accounts(id), currency TEXT NOT NULL,
    amount TEXT NOT NULL, PRIMARY KEY (account_id, currency)
);
CREATE TABLE IF NOT EXISTS symbols (
    symbol TEXT PRIMARY KEY, market TEXT NOT NULL, currency TEXT NOT NULL,
    listing_date TEXT, is_etf INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    account_id TEXT NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL REFERENCES symbols(symbol),
    legacy_symbol TEXT, market TEXT NOT NULL, currency TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0), avg_cost TEXT NOT NULL,
    available_qty INTEGER NOT NULL CHECK (available_qty BETWEEN 0 AND qty),
    lot_gap_date TEXT NOT NULL DEFAULT '', restricted_on TEXT,
    PRIMARY KEY (account_id, symbol, lot_gap_date)
);
CREATE TABLE IF NOT EXISTS requests (
    account_id TEXT NOT NULL REFERENCES accounts(id), kind TEXT NOT NULL,
    request_id TEXT NOT NULL, request_hash TEXT NOT NULL, result_ref TEXT NOT NULL,
    PRIMARY KEY (account_id, kind, request_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS paper_create_request ON requests(request_id) WHERE kind='create';
CREATE TABLE IF NOT EXISTS withholdings (
    account_id TEXT NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL,
    lot_gap_date TEXT NOT NULL, coeffs TEXT NOT NULL, amount TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol, lot_gap_date)
);
CREATE TABLE IF NOT EXISTS orders (
    fee_params TEXT NOT NULL, id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
    client_order_id TEXT NOT NULL, request_hash TEXT NOT NULL,
    symbol TEXT NOT NULL REFERENCES symbols(symbol), side TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0), type TEXT NOT NULL, limit_price TEXT,
    submitted_at TEXT NOT NULL, next_fill_instant TEXT NOT NULL,
    session_date TEXT NOT NULL, phase TEXT NOT NULL, commitment_utc TEXT NOT NULL,
    cancel_requested_at TEXT, status TEXT NOT NULL, reason_code TEXT, note TEXT, source TEXT NOT NULL,
    UNIQUE (account_id, client_order_id)
);
CREATE INDEX IF NOT EXISTS paper_orders_open ON orders(account_id, status, next_fill_instant);
CREATE TABLE IF NOT EXISTS fx_rates(currency TEXT,day TEXT,rate TEXT,PRIMARY KEY(currency,day));
CREATE TABLE IF NOT EXISTS pending_rates(account_id TEXT,date TEXT,fx TEXT,PRIMARY KEY(account_id,date));
CREATE TABLE IF NOT EXISTS fx_orders (
    id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id), from_ccy TEXT NOT NULL,
    to_ccy TEXT NOT NULL, from_amount TEXT, to_amount TEXT, trigger_instant TEXT NOT NULL,
    status TEXT NOT NULL, rate TEXT, rate_bar_label TEXT, rate_source TEXT,
    linked_order_id TEXT REFERENCES orders(id)
);
CREATE TABLE IF NOT EXISTS fills (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
    account_id TEXT NOT NULL REFERENCES accounts(id), session_date TEXT NOT NULL,
    fill_instant TEXT NOT NULL, price TEXT NOT NULL, qty INTEGER NOT NULL,
    fee TEXT NOT NULL, fee_breakdown TEXT NOT NULL, data_source TEXT NOT NULL,
    rules_version TEXT NOT NULL, hindsight INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS fills_by_order ON fills(order_id);
CREATE TABLE IF NOT EXISTS nav (
    account_id TEXT NOT NULL REFERENCES accounts(id), date TEXT NOT NULL, nav_base TEXT NOT NULL,
    cash_base TEXT NOT NULL, market_value_base TEXT NOT NULL, fx TEXT NOT NULL,
    benchmark_close TEXT, hindsight INTEGER NOT NULL, provisional INTEGER NOT NULL,
    isolation_level TEXT, PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS nav_holdings (
    account_id TEXT NOT NULL, date TEXT NOT NULL, marks TEXT NOT NULL,
    PRIMARY KEY (account_id, date),
    FOREIGN KEY (account_id, date) REFERENCES nav(account_id, date) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS nav_pending (
    account_id TEXT NOT NULL REFERENCES accounts(id), date TEXT NOT NULL, ready_at_utc TEXT NOT NULL,
    cash_base TEXT NOT NULL, positions TEXT NOT NULL, PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS stock_release(symbol TEXT,day TEXT,release TEXT,PRIMARY KEY(symbol,day));
CREATE TABLE IF NOT EXISTS fractional_cash(account_id TEXT,symbol TEXT,day TEXT,amount TEXT,currency TEXT);
CREATE TABLE IF NOT EXISTS dividend_dates (
    symbol TEXT,ex_date TEXT,pay_date TEXT NOT NULL,PRIMARY KEY(symbol,ex_date)
);
CREATE TABLE IF NOT EXISTS dividend_receivables (
    account_id TEXT REFERENCES accounts(id),symbol TEXT REFERENCES symbols(symbol),
    market TEXT NOT NULL,currency TEXT NOT NULL,ex_date TEXT,amount TEXT NOT NULL,pay_date TEXT,
    PRIMARY KEY(account_id,symbol,ex_date)
);
CREATE TABLE IF NOT EXISTS corporate_events (
    symbol TEXT NOT NULL, ex_date TEXT NOT NULL, ratio TEXT NOT NULL, cash_per_share TEXT NOT NULL,
    source TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (symbol, ex_date)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id), instant TEXT NOT NULL,
    kind TEXT NOT NULL, code TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_events_account ON events(account_id, instant, id);
"""


_DDL_DIGEST = sha256(_SCHEMA.encode()).hexdigest()


def encode(value) -> str:
    """Encode structured ledger data deterministically, retaining Decimal strings."""
    return json.dumps(value, default=str, sort_keys=True, separators=(",", ":"), allow_nan=False)


def pending_dates(db, aid: str) -> set[str]:
    """Read captured dates without exposing unsettled cash or holdings.

    Args:
        db: Open Paper database, possibly from an earlier version.
        aid: Local account ID.

    Returns:
        Dates awaiting a confirmed valuation.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_pending'").fetchone():
        return set()
    return {r[0] for r in db.execute("SELECT date FROM nav_pending WHERE account_id=?", (aid,))}


def fx_window(day):
    """Return the inclusive completed-quote window used at settlement.

    Args:
        day: UTC date of the close.

    Returns:
        Earliest and latest eligible exchange rate dates.
    """
    last = day - timedelta(days=2)
    return last - timedelta(days=7), last


def closing_cash_legs(fx, total, base, close):
    """Reconcile recorded Paper currency legs, including reserved cash once.

    Args:
        fx: Decoded settlement disclosure.
        total: Frozen base-currency cash.
        base: Account currency if known.
        close: Ledger session date.

    Returns:
        Verified currency breakdown or None for a legacy or empty disclosure.

    Raises:
        ValueError: Inconsistent amounts, currency, conversion or reservation.
        ArithmeticError: Invalid decimal amount.
    """
    if not isinstance(fx, dict) or not {"cash", "reserved_fx"}.intersection(fx):
        return None
    amounts, held, rates = fx.get("cash"), fx.get("reserved_fx"), fx.get("rates")
    if (not isinstance(amounts, dict) or not isinstance(held, dict) or not isinstance(rates, dict)
            or not held.keys() <= amounts.keys()):
        raise ValueError("Incomplete Paper cash disclosure")
    day = fx.get("day")
    if day is not None:
        first, last = fx_window(date.fromisoformat(close))
        if not isinstance(day, str) or not first <= date.fromisoformat(day) <= last:
            raise ValueError("Cash rate outside settlement window")
    converted = Decimal(0)
    legs = []
    for code, raw in sorted(amounts.items()):
        amount = decimal(raw)
        reserved = decimal(held.get(code, 0))
        rate = decimal(rates.get(code, 0))
        if (code not in {"USD", "HKD", "CNY"} or money(amount) != amount
                or money(reserved) != reserved or not 0 <= reserved <= amount
                or rate <= 0 or (code == base and rate != 1) or (base and code != base and not day)):
            raise ValueError("Invalid Paper cash currency or reservation")
        value = amount * rate
        if not all(math.isfinite(float(v)) for v in (amount, rate, value)):
            raise ValueError("Invalid Paper cash amount")
        converted += value
        legs.append(dict(currency=code, amount=float(amount), rate=float(rate), value=float(value),
                         reserved_fx=float(reserved)))
    if money(converted) != decimal(total):
        raise ValueError("Unreconciled Paper cash")
    return dict(basis="ledger", legs=legs, rate_date=day) if legs else None


def _dividend_legs(fx, total, base, close):
    """Rebuild unpaid amounts from the currencies and rates frozen with this close."""
    amounts = fx.get("dividend_receivables")
    rates = fx.get("rates")
    if not isinstance(amounts, dict) or not amounts or not isinstance(rates, dict):
        raise ValueError("Missing dividend currency evidence")
    legs = []
    converted = Decimal(0)
    day = fx.get("day")
    if day is not None:
        first, last = fx_window(date.fromisoformat(close))
        if not first <= date.fromisoformat(day) <= last:
            raise ValueError("Dividend rate outside settlement window")
    for code, raw in sorted(amounts.items()):
        amount = decimal(raw)
        rate = decimal(rates.get(code, 0))
        if (code not in {"USD", "HKD", "CNY"} or amount < 0 or money(amount) != amount
                or rate <= 0 or (code == base and rate != 1) or (base and code != base and not day)):
            raise ValueError("Invalid dividend currency evidence")
        value = amount * rate
        if not all(math.isfinite(float(v)) for v in (amount, rate, value)):
            raise ValueError("Invalid dividend amount")
        converted += value
        legs.append(dict(currency=code, amount=float(amount), rate=float(rate), value=float(value)))
    if money(converted) != total:
        raise ValueError("Unreconciled dividend currencies")
    return dict(total=float(total), rate_date=day, legs=legs)


# Basket request keys are "<binding_id>:<session_date>". A switch can
# leave the previous binding's unexecuted next-day target in the ledger.
# Bind the account and binding once, keeping the date lookup uncorrelated.
OTHER_BASKET_DATES_SQL = """
    SELECT substr(request_id, -10) FROM requests
    WHERE account_id=? AND kind='basket' AND substr(request_id, -11, 1)=':'
      AND substr(request_id, 1, length(request_id)-11) != ?
"""


def basket_conflict(db, account, market: str) -> tuple[str, str] | None:
    """Check receipts and strategy orders belonging to the active binding.

    Args:
        db: Paper ledger connection.
        account: Strategy account row.
        market: Exchange calendar of the strategy.

    Returns:
        First inconsistent session and reason, or None. A skipped rebalance
        can have a target without a receipt when it issued no orders.
    """
    from .calendar import session

    aid, binding = account["id"], account["binding_id"]
    prefix = binding + ":"
    # Order dates can change on rescheduling. The client ID retains the
    # original basket key for both weight and explicit-order strategies.
    rows = db.execute(
        """WITH used(request_id) AS (
               SELECT request_id FROM requests
               WHERE account_id=? AND kind='basket' AND instr(request_id,?)=1
               UNION
               SELECT substr(client_order_id,1,length(?)+10) FROM orders
               WHERE account_id=? AND source='strategy' AND instr(client_order_id,?)=1
           )
           SELECT substr(u.request_id,length(?)+1),t.version_sha256,b.request_hash,b.result_ref
           FROM used u
           LEFT JOIN strategy_targets t ON t.account_id=? AND t.binding_id=?
             AND t.session_date=substr(u.request_id,length(?)+1)
           LEFT JOIN requests b ON b.account_id=? AND b.kind='basket' AND b.request_id=u.request_id
           ORDER BY u.request_id""",
        (aid, prefix, prefix, aid, prefix, prefix, aid, binding, prefix, aid),
    )
    for day, version, receipt, opened in rows:
        try:
            parsed = date.fromisoformat(day)
        except (TypeError, ValueError):
            raise ValueError("strategy_digest_mismatch") from None
        if day != parsed.isoformat():
            raise ValueError("strategy_digest_mismatch")
        if version is None or receipt is None:
            return day, "missing"
        if version != receipt:
            return day, "version"
        current = session(market, parsed)
        if current is None or opened != timestamp(current.opens):
            return day, "opening"
    return None


def checked_decision(raw, interface, *, isolation=None, symbols=None, historical=False):
    """Read one saved decision before execution or performance attribution.

    Args:
        raw: Stored strategy target JSON.
        interface: Execution interface of the bound strategy.
        isolation: Recorded close isolation, when reconciling a settled day.
        symbols: Bound execution symbols for weight and order strategies.
        historical: Require a historical weight decision from the backtest driver.

    Returns:
        The decision envelope with its original payload.

    Raises:
        ValueError: Ambiguous fields, incompatible payload or conflicting isolation.
    """
    field, kind = {
        "generate": ("weights", dict),
        "orders": ("orders", list),
        "personal": ("observation", dict),
    }.get(interface, (None, None))
    # Only the in-memory backtest driver can select this policy. Never
    # infer it from a stored account, target or NAV row.
    levels = ("historical",) if historical else ("isolated", "builtin", "none")
    data = evidence_json(raw)
    if ((historical and interface != "generate") or not field or not isinstance(data, dict) or set(data) != {"isolation", field}
            or not isinstance(data[field], kind) or data["isolation"] not in levels
            or (isolation is not None and data["isolation"] != isolation)):
        raise ValueError("invalid_paper_decision")
    value = data[field]
    if interface == "generate":
        if ((symbols is not None and set(value) != set(symbols))
                or any(type(w) not in (int, float) or not 0 <= w <= 1 for w in value.values())
                or math.fsum(value.values()) > 1 + 1e-12):
            raise ValueError("invalid_strategy_weights")
    elif interface == "orders":
        from .matching.strategy_api import parse_orders

        parse_orders(value, "stored decision")
        for row in value:
            if ((symbols is not None and row["symbol"] not in symbols)
                    or type(row["qty"]) is not int or not 0 < row["qty"] <= 2**63 - 1
                    or "reason" not in row or "limit" not in row
                    or (row["limit"] is not None and row["limit"] <= 0)):
                raise ValueError("invalid_strategy_order")
    else:
        pool, ranked, marks = value.get("pool"), value.get("ranked"), value.get("marks")
        if (not isinstance(pool, list) or not isinstance(ranked, list) or not isinstance(marks, dict)
                or any(not isinstance(code, str) or not code for code in pool + ranked)
                or len(pool) != len(set(pool)) or len(ranked) != len(set(ranked))
                or not set(ranked) <= set(marks) <= set(pool)
                or any(type(price) not in (int, float) or not 0 < price < math.inf for price in marks.values())):
            raise ValueError("invalid_personal_observation")
    return data


def applied_flows(db, aid, *, limit=-1):
    """Restore in-kind transfer amounts before measuring performance.

    Args:
        db: Read connection to a Paper ledger with shadow_flows.
        aid: Account ID.
        limit: Number of recent transfers, or -1 for all.

    Returns:
        Dated amounts. An inconsistent asset bundle has an invalid amount,
        so callers can flag its date without hiding unaffected accounts.
    """
    flows = dict(db.execute(
        """SELECT day,amount FROM shadow_flows WHERE account_id=? AND applied=1
           ORDER BY day DESC LIMIT ?""", (aid, limit),
    ))
    if not flows or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shadow_assets'"
    ).fetchone():
        return flows
    for day, cash, raw in db.execute(
        "SELECT day,cash,moves FROM shadow_assets WHERE account_id=? AND day>=?", (aid, min(flows)),
    ):
        if day not in flows:
            continue
        try:
            moves = evidence_json(raw)
            if not isinstance(moves, dict) or not moves:
                raise ValueError
            amount = decimal(cash)
            for move in moves.values():
                qty, mark = move["qty"], decimal(move["mark"])
                if type(qty) is not int or not qty or mark <= 0:
                    raise ValueError
                amount += qty * mark
            # Older journals serialized the total through a float. Only
            # accept that exact representation or the unrounded amount.
            if decimal(flows[day]) not in (amount, decimal(float(amount))):
                raise ValueError
            flows[day] = str(amount)
        except (ArithmeticError, KeyError, TypeError, ValueError):
            flows[day] = None
    return flows


def closing_marks_sql(db) -> str:
    """Select the holdings captured with a NAV row aliased as n.

    Args:
        db: Open Paper ledger, including read-only legacy databases.

    Returns:
        A scalar SQL expression or NULL for ledgers predating closing marks.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_holdings'").fetchone():
        return "NULL"
    return "(SELECT marks FROM nav_holdings WHERE account_id=n.account_id AND date=n.date)"


def _check_closing_marks(raw, invested, fx, base, day):
    """Reproduce settlement from the recorded lots, without repricing history."""
    from .prices import _CURRENCIES, normalize

    lots = evidence_json(raw)
    if not isinstance(lots, list):
        raise ValueError("Invalid closing lots")
    rates = fx.get("rates", {}) if isinstance(fx, dict) else {}
    prices = {}
    total = Decimal(0)
    for lot in lots:
        if not isinstance(lot, dict) or not isinstance(lot.get("symbol"), str):
            raise ValueError("Invalid closing instrument")
        symbol, market = normalize(lot["symbol"])
        code = _CURRENCIES[market]
        qty = lot.get("qty")
        close = decimal(lot.get("close"))
        rate = decimal(lot.get("conversion", 1))
        if (lot["symbol"] != symbol or lot.get("market") != market or lot.get("currency") != code
                or type(qty) is not int or qty <= 0 or close <= 0 or rate <= 0
                or prices.setdefault(symbol, close) != close):
            raise ValueError("Inconsistent closing instrument")
        if base and code != base:
            first, last = fx_window(date.fromisoformat(day))
            if (not isinstance(rates, dict) or decimal(rates.get(code)) != rate
                    or not first <= date.fromisoformat(fx.get("day")) <= last):
                raise ValueError("Unverified closing conversion")
        elif rate != 1:
            raise ValueError("Invalid base currency conversion")
        value = close * qty * rate
        if decimal(lot.get("value")) != value:
            raise ValueError("Invalid closing lot value")
        total += value
    if money(total) != invested:
        raise ValueError("Unreconciled closing lots")
    return total


def closing_balance(row, *, base=None, disclosure=None, exact_marks=False) -> tuple[Decimal, Decimal, Decimal]:
    """Reconcile a stored close using settlement precision.

    Args:
        row: Ledger valuation with base currency balances.
        base: Account currency for checking the frozen exchange rates.
        disclosure: Optional output for the confirmed dividend breakdown.
        exact_marks: After checking posted cents, use captured lot values for
            performance against unrounded in-kind transfers.

    Returns:
        Net assets, cash and invested value.

    Raises:
        ValueError: Nonfinite or inconsistent balances.
        ArithmeticError: Malformed or out-of-range decimal.
    """
    nav, cash, invested = (decimal(row[key]) for key in ("nav_base", "cash_base", "market_value_base"))
    # Legacy balances reconcile without optional FX disclosure. An unreadable
    # disclosure can never account for a missing amount in NAV.
    try:
        fx = evidence_json(row["fx"]) if "fx" in row.keys() else {}
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        fx = {}
    receivable = decimal(fx.get("dividend_receivable_base", 0)) if isinstance(fx, dict) else Decimal(0)
    if receivable < 0 or money(receivable) != receivable:
        raise ValueError("Invalid dividend receivable")
    if money(cash + invested + receivable) != nav or money(cash) != cash or money(invested) != invested:
        raise ValueError("Unreconciled Paper balance")
    closing_cash_legs(fx, cash, base, row["date"])
    if "closing_marks" in row.keys() and row["closing_marks"] is not None:
        total = _check_closing_marks(row["closing_marks"], invested, fx, base, row["date"])
        if exact_marks:
            nav, invested = cash + total + receivable, total
    if receivable or (isinstance(fx, dict) and "dividend_receivables" in fx):
        detail = _dividend_legs(fx, receivable, base, row["date"])
        if disclosure is not None:
            disclosure["dividend_receivable"] = detail
    return nav, cash, invested


def timestamp(instant: datetime) -> str:
    """Encode an aware timestamp in sortable fixed-width UTC form."""
    return utc(instant).isoformat(timespec="microseconds")


class Ledger:
    """Ledger tables on one SQLite connection, owned by the caller."""

    def __init__(self, connection: sqlite3.Connection, *, readonly=False):
        """Initialize an idle, caller-owned connection.

        Raises:
            ValueError: The connection has an active transaction.
            RuntimeError: The schema version is unsupported.
        """
        if connection.in_transaction and not readonly:
            raise ValueError("Paper ledger requires an idle connection")
        self.connection = connection
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        if readonly:
            connection.execute("PRAGMA query_only=ON")
            return
        # SQLite may return BUSY immediately when two first writers both
        # upgrade a fresh database to WAL. Retry only this pre-write step.
        deadline = monotonic() + 5
        while True:
            try:
                connection.execute("PRAGMA journal_mode = WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or monotonic() >= deadline:
                    raise
                sleep(0.01)
        connection.execute("PRAGMA foreign_keys = ON")
        # Existing ledgers need no write lock or repeated DDL when the exact
        # schema has been applied. Older ledgers still take the full upgrade.
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
            meta = dict(
                connection.execute("SELECT key,value FROM meta WHERE key IN ('schema_version','ddl_digest')")
            )
            if meta.get("schema_version") == _SCHEMA_VERSION and meta.get("ddl_digest") == _DDL_DIGEST:
                return
        with self.transaction():
            # A five-minute limit order can fill on several bars. Rebuild only
            # older ledgers whose order_id still has a UNIQUE constraint.
            single_fill = any(
                idx["unique"] and [col["name"] for col in connection.execute(
                    "SELECT name FROM pragma_index_info(?)", (idx["name"],)
                )] == ["order_id"] for idx in connection.execute("PRAGMA index_list(fills)")
            )
            if single_fill:
                connection.execute("ALTER TABLE fills RENAME TO single_fills")
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            if single_fill:
                connection.execute("INSERT INTO fills SELECT * FROM single_fills")
                connection.execute("DROP TABLE single_fills")
            connection.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (_SCHEMA_VERSION,))
            connection.execute("INSERT OR REPLACE INTO meta VALUES('ddl_digest',?)", (_DDL_DIGEST,))
            version = connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
            if version != _SCHEMA_VERSION:
                raise RuntimeError(f"Unsupported paper ledger schema: {version}")

    @classmethod
    @contextmanager
    def open(cls, path: str | Path):
        """Open and own a connection to the supplied database path.

        Args:
            path: SQLite database file, or :memory:.

        Yields:
            Ledger with an open connection.
        """
        connection = sqlite3.connect(path)
        try:
            yield cls(connection)
        finally:
            connection.close()

    @contextmanager
    def transaction(self):
        """Yield the connection in an immediate transaction and roll back on failure."""
        if self.connection.in_transaction:
            # A funded replay owns one outer transaction, including its
            # subaccounts, target decisions, price imports and checkpoint.
            point = "paper_" + uuid4().hex
            self.connection.execute(f"SAVEPOINT {point}")
            try:
                yield self.connection
            except BaseException:
                self.connection.execute(f"ROLLBACK TO {point}")
                raise
            finally:
                self.connection.execute(f"RELEASE {point}")
            return
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def account(self, account_id: str) -> sqlite3.Row:
        """Return the current account row.

        Raises:
            KeyError: The account does not exist.
        """
        row = self.connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise KeyError(account_id)
        return row

    def create(
        self,
        label: str,
        currency: str,
        amount,
        as_of: datetime,
        *,
        request_id: str,
        fee_schedule: str = "engine",
        fee_overrides: dict | None = None,
        hk_lot_sizes: dict | None = None,
        opening=None,
        automatic=True,
    ) -> str:
        """Open an idempotent manual account with starting cash.

        Args:
            label: Display label.
            currency: Base currency.
            amount: Starting base-currency cash.
            as_of: Injected creation time.
            request_id: Stable ID for this creation request.
            fee_schedule: Fee schedule name.
            fee_overrides: Fee overrides by market.
            hk_lot_sizes: HK board-lot overrides by normalized symbol.
            automatic: Initial automatic settlement preference.
            opening: Optional prevalidated account setup applied in the same transaction.

        Returns:
            Account ID.

        Raises:
            ValueError: Invalid currency, cash, lot size, fees, or request ID conflict.
        """
        from .fill import RULES_VERSION

        amount = decimal(amount)
        if amount < 0 or currency not in {"CNY", "HKD", "USD"} or not request_id.strip():
            raise ValueError("Invalid opening cash or request ID")
        amount = money(amount)
        overrides = fee_overrides or {}
        lots = hk_lot_sizes or {}
        if any(type(lot) is not int or lot <= 0 for lot in lots.values()):
            raise ValueError("Invalid Hong Kong lot size")
        for market in ("cn_a", "hk", "us"):
            snapshot(fee_schedule, market, overrides.get(market, {}))
        created = timestamp(as_of)
        state = {"cash": {currency: str(amount)}, "positions": []}
        inputs = [label, currency, amount, fee_schedule, overrides, lots]
        if opening is not None:
            inputs.append(opening.identity)
        if not automatic:
            inputs.append("manual")
        request = encode(inputs)
        with self.transaction() as db:
            prior = db.execute(
                "SELECT result_ref, request_hash FROM requests WHERE kind='create' AND request_id=?",
                (request_id,),
            ).fetchone()
            if prior:
                if prior["request_hash"] != request:
                    raise ValueError("request_id_conflict")
                return prior["result_ref"]
            account_id = uuid4().hex
            db.execute(
                """INSERT INTO accounts (id, label, base_currency, created_at, cursor_utc, initial_state,
                fee_schedule, fee_overrides, hk_lot_sizes, rules_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    account_id,
                    label,
                    currency,
                    created,
                    created,
                    encode(state),
                    fee_schedule,
                    encode(overrides),
                    encode(lots),
                    RULES_VERSION,
                ),
            )
            db.execute(
                "INSERT INTO requests VALUES (?, 'create', ?, ?, ?)",
                (account_id, request_id, request, account_id),
            )
            db.execute("INSERT INTO tracking_defaults VALUES (?,?)", (account_id, int(automatic)))
            self.set_cash(account_id, currency, amount)
            self.event(account_id, as_of, "lifecycle", "create", state)
            if opening is not None:
                opening.apply(self, account_id, as_of)
        return account_id

    def cash(self, account_id: str, currency: str) -> Decimal:
        """Read a currency balance, using zero for an unopened currency leg."""
        row = self.connection.execute(
            "SELECT amount FROM cash_balances WHERE account_id=? AND currency=?",
            (account_id, currency),
        ).fetchone()
        return Decimal(row[0]) if row else Decimal(0)

    def set_cash(self, account_id: str, currency: str, amount: Decimal) -> None:
        """Set a currency balance inside the caller's ledger transaction."""
        self.connection.execute(
            """INSERT INTO cash_balances VALUES (?, ?, ?)
            ON CONFLICT(account_id, currency) DO UPDATE SET amount=excluded.amount""",
            (account_id, currency, str(money(amount))),
        )

    def event(self, account_id: str, as_of: datetime, kind: str, code: str, detail: dict) -> None:
        """Append a typed event inside the caller's ledger transaction."""
        self.connection.execute(
            "INSERT INTO events(account_id, instant, kind, code, detail) VALUES (?, ?, ?, ?, ?)",
            (account_id, timestamp(as_of), kind, code, encode(detail)),
        )

    def bump(self, account_id: str) -> None:
        """Increment the optimistic account sequence inside the write transaction."""
        self.connection.execute("UPDATE accounts SET ledger_seq=ledger_seq+1 WHERE id=?", (account_id,))
