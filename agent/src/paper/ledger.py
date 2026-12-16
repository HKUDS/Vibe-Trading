"""SQLite persistence for the paper ledger, with caller-owned storage."""

from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import monotonic, sleep
from uuid import uuid4

from src.notifications.contracts import JOURNAL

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
CREATE TABLE IF NOT EXISTS nav_pending (
    account_id TEXT NOT NULL REFERENCES accounts(id), date TEXT NOT NULL, ready_at_utc TEXT NOT NULL,
    cash_base TEXT NOT NULL, positions TEXT NOT NULL, PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS stock_release(symbol TEXT,day TEXT,release TEXT,PRIMARY KEY(symbol,day));
CREATE TABLE IF NOT EXISTS fractional_cash(account_id TEXT,symbol TEXT,day TEXT,amount TEXT,currency TEXT);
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
