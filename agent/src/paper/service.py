"""Shared, sandbox-only service for user-facing paper account operations."""

from contextlib import closing
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.config.paths import get_runtime_root

from .binding import prepare
from .ledger import Ledger, encode, timestamp
from .migration import migrate
from .orders import cancel, submit
from .personal import SOURCE
from .prices import Prices, lookup, normalize
from .calendar import local_day, next_session
from .settle import settle


_LEGACY_DIRNAME = "paper-trading"


class OpeningPosition(BaseModel):
    """Whole-share opening inventory in the security's quote currency."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    symbol: str = Field(min_length=1, max_length=64)
    qty: int = Field(gt=0, strict=True)
    avg_cost: Decimal = Field(gt=0, max_digits=18, decimal_places=4)


@dataclass
class _Opening:
    positions: list
    binding: object
    start: str

    @property
    def identity(self):
        return [
            self.start,
            [p.model_dump() for p, _ in self.positions],
            self.binding.identity if self.binding else None,
        ]

    def apply(self, ledger, aid, now):
        db = ledger.connection
        account = ledger.account(aid)
        initial = json.loads(account["initial_state"])
        for pos, item in self.positions:
            db.execute(
                "INSERT OR IGNORE INTO symbols VALUES(?,?,?,?,?)",
                (item.symbol, item.market, item.currency, item.listing_date, int(item.is_etf)),
            )
            db.execute(
                """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                          VALUES(?,?,?,?,?,?,?)""",
                (aid, item.symbol, item.market, item.currency, pos.qty, str(pos.avg_cost), pos.qty),
            )
            initial["positions"].append({**pos.model_dump(), "symbol": item.symbol})
        db.execute("UPDATE accounts SET initial_state=? WHERE id=?", (encode(initial), aid))
        if self.start == "next_session":
            market = {"USD": "us", "CNY": "cn_a", "HKD": "hk"}[account["base_currency"]]
            first = next_session(market, local_day(market, now) + timedelta(days=1))
            db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?", (timestamp(first.opens), aid))
        if self.binding:
            if self.positions and self.binding.strategy.source == SOURCE:
                raise ValueError("missing_inherited_position_history")
            self.binding.apply(ledger, aid, now)


class PaperAction(BaseModel):
    """One bounded request. Timestamps and execution provenance are server-owned."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    action: Literal["create", "order", "cancel", "settle", "attach", "detach", "hide", "fx"]
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    label: str | None = Field(default=None, min_length=1, max_length=80)
    base_currency: Literal["USD", "HKD", "CNY"] | None = None
    from_ccy: Literal["CNY", "HKD", "USD"] | None = None
    to_ccy: Literal["CNY", "HKD", "USD"] | None = None
    cash: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    positions: list[OpeningPosition] | None = Field(default=None, max_length=200)
    automatic: bool | None = None
    start: Literal["today", "next_session"] | None = None
    strategy_ref: str | None = Field(default=None, min_length=1)
    symbol: str | None = Field(default=None, min_length=1, max_length=64)
    side: Literal["buy", "sell"] | None = None
    qty: int | None = Field(default=None, gt=0, strict=True)
    limit_price: Decimal | None = Field(default=None, gt=0)
    lot_size: int | None = Field(default=None, gt=0, strict=True)
    order_id: str | None = Field(default=None, min_length=1)
    hidden: bool | None = None


def _performance(rows, flows=None):
    wealth = peak = Decimal(1)
    drawdown = Decimal(0)
    previous = None
    count = 0
    for row in rows:
        if row["hindsight"] or row["provisional"]:
            previous = None
            continue
        value = Decimal(row["nav_base"])
        if previous is not None:
            previous += (flows or {}).get(row["date"], 0)
        if previous and previous > 0:
            wealth *= value / previous
            peak = max(peak, wealth)
            drawdown = min(drawdown, wealth / peak - 1)
            count += 1
        previous = value
    return {
        "total_return": float(wealth - 1) if count else None,
        "max_drawdown": float(drawdown) if count else None,
        "return_periods": count,
    }


def _detail(ledger, aid):
    account = dict(ledger.account(aid))
    db = ledger.connection
    for key in ("strategy_config", "initial_state", "strategy_path", "fee_overrides"):
        account.pop(key)
    account["hk_lot_sizes"] = json.loads(account["hk_lot_sizes"])
    account["cash"] = {
        r["currency"]: r["amount"]
        for r in db.execute("SELECT * FROM cash_balances WHERE account_id=?", (aid,))
    }
    account["positions"] = [
        dict(r) for r in db.execute("SELECT * FROM positions WHERE account_id=? ORDER BY symbol", (aid,))
    ]
    account["fx_orders"] = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM fx_orders WHERE account_id=? ORDER BY trigger_instant DESC LIMIT 50", (aid,)
        )
    ]
    account["orders"] = [
        dict(r)
        for r in db.execute(
            """SELECT id,symbol,qty,side,type,limit_price,status,reason_code,submitted_at,next_fill_instant,source
        FROM orders WHERE account_id=? ORDER BY status IN ('open','cancel_pending') DESC,submitted_at DESC
        LIMIT 100""",
            (aid,),
        )
    ]
    account["fills"] = [
        dict(r)
        for r in db.execute(
            """SELECT f.*,o.symbol,o.side FROM fills f JOIN orders o ON o.id=f.order_id
           WHERE f.account_id=? ORDER BY fill_instant DESC LIMIT 50""",
            (aid,),
        )
    ]
    account["events"] = [
        dict(r, detail=json.loads(r["detail"]))
        for r in db.execute("SELECT * FROM events WHERE account_id=? ORDER BY id DESC LIMIT 50", (aid,))
    ]
    account["versions"] = [
        dict(r)
        for r in db.execute(
            "SELECT binding_id,sha256,stored_at_utc FROM strategy_versions WHERE account_id=? ORDER BY stored_at_utc",
            (aid,),
        )
    ]
    nav = [dict(r) for r in db.execute("SELECT * FROM nav WHERE account_id=? ORDER BY date", (aid,))]
    from src.personal.comparison import compare

    account["comparison"] = compare(ledger, aid)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_reports'").fetchone():
        daily = db.execute("SELECT report FROM daily_reports WHERE account_id=?", (aid,)).fetchone()
        if daily:
            account["daily"] = json.loads(daily[0])
    flows = {
        r[0]: Decimal(r[1])
        for r in db.execute("SELECT day,amount FROM shadow_flows WHERE account_id=? AND applied=1", (aid,))
    }
    account["report"] = _performance(nav, flows)
    account["nav"] = nav[-250:]
    return account


def _query(ledger, action, aid, include_hidden, offset, limit):
    db = ledger.connection
    if action == "list":
        return [
            dict(r)
            for r in db.execute(
                """SELECT id,label,base_currency,mode,hidden,created_at,cursor_utc,legacy_market,ledger_seq,
               EXISTS(SELECT 1 FROM shadow_links WHERE account_id=accounts.id) AS shadow
               FROM accounts WHERE hidden=0 OR ? ORDER BY created_at DESC LIMIT ? OFFSET ?""",
                (include_hidden, limit, offset),
            )
        ]
    if not aid:
        raise ValueError("account_id required")
    ledger.account(aid)
    if action == "show":
        return _detail(ledger, aid)
    if action == "history":
        return [
            dict(r)
            for r in db.execute(
                "SELECT * FROM nav WHERE account_id=? ORDER BY date DESC LIMIT ? OFFSET ?",
                (aid, limit, offset),
            )
        ]
    raise ValueError("unknown_paper_query")


def read(action: str, account_id=None, *, include_hidden=False, offset=0, limit=100):
    """Query account history without running user code or advancing settlement.

    Args:
        action: list, show or history.
        account_id: Required for a single account.
        include_hidden: Include hidden accounts.
        offset: Rows to skip.
        limit: Page size from 1 through 500.

    Returns:
        Account detail or a page of rows.
    """
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("invalid_page")
    root = get_runtime_root()
    path = root / "paper" / "paper.db"
    old = root / _LEGACY_DIRNAME / "accounts.db"
    if not path.exists() and not old.is_file():
        if action == "list":
            return []
        raise KeyError(account_id)
    # Older stores are upgraded on the first write. Preview the upgrade in memory.
    with closing(sqlite3.connect(":memory:")) as preview:
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                if (
                    not old.is_file()
                    and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shadow_links'"
                    ).fetchone()
                ):
                    return _query(
                        Ledger(db, readonly=True), action, account_id, include_hidden, offset, limit
                    )
                db.backup(preview)
        ledger = Ledger(preview)
        migrate(ledger, old, datetime.now(UTC))
        return _query(ledger, action, account_id, include_hidden, offset, limit)


def _check(req):
    required = {
        "fx": ("account_id", "request_id", "cash", "from_ccy", "to_ccy"),
        "create": ("label", "cash", "base_currency", "request_id"),
        "order": ("account_id", "symbol", "side", "qty", "request_id"),
        "cancel": ("account_id", "order_id"),
        "settle": ("account_id",),
        "attach": ("account_id", "strategy_ref", "request_id"),
        "detach": ("account_id", "request_id"),
        "hide": ("account_id", "hidden"),
    }[req.action]
    extra = {"create": ("strategy_ref", "positions", "start", "automatic"), "order": ("limit_price", "lot_size")}.get(
        req.action, ()
    )
    missing = [k for k in required if getattr(req, k) is None]
    if missing:
        raise ValueError("Missing: " + ", ".join(missing))
    unexpected = set(req.model_dump(exclude_none=True)) - set(required + extra) - {"action"}
    if unexpected:
        raise ValueError("Unexpected: " + ", ".join(sorted(unexpected)))


def _apply(ledger, req, now, deadline):
    prices = Prices(ledger)
    aid = req.account_id
    action = req.action
    if action == "create":
        binding = prepare(prices, req.strategy_ref, now, deadline=deadline) if req.strategy_ref else None
        inventory = {}
        for pos in req.positions or []:
            symbol, market = normalize(pos.symbol)
            if symbol in inventory:
                raise ValueError("duplicate_position")
            if binding and symbol not in binding.strategy.symbols.values():
                raise ValueError("held_symbols_outside_strategy")
            item = lookup(symbol, market, deadline)
            if item.currency != req.base_currency:
                raise ValueError("opening_currency_mismatch")
            inventory[symbol] = (pos, item)
        opening = _Opening(list(inventory.values()), binding, req.start or "today")
        aid = ledger.create(
            req.label, req.base_currency, req.cash, now, request_id=req.request_id, opening=opening, automatic=req.automatic is not False
        )
        return _detail(ledger, aid)
    account = ledger.account(aid)
    if (
        action not in ("settle", "hide")
        and ledger.connection.execute("SELECT 1 FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
    ):
        raise ValueError("managed_shadow_account")
    if action in ("attach", "detach") and account["mode"] == "strategy":
        status = settle(ledger, prices, aid, now, deadline=deadline)
        if status.status != "settled":
            return {**asdict(status), "cursor_utc": status.cursor_utc.isoformat(), "account_id": aid}
        account = ledger.account(aid)
        from .calendar import session

        market = normalize(json.loads(account["strategy_config"])["codes"][0].removeprefix("local:"))[1]
        current = session(market, local_day(market, now))
        if current and current.commitment <= now < current.opens:
            raise ValueError("wait_for_settlement")
    if action in ("settle", "order", "fx"):
        status = settle(ledger, prices, aid, now, deadline=deadline)
        if action == "settle" or status.status != "settled":
            return {**asdict(status), "cursor_utc": status.cursor_utc.isoformat(), "account_id": aid}
        if action == "fx":
            from . import fx

            return fx.submit(ledger, account, req, now)
        result = submit(
            ledger,
            prices,
            aid,
            symbol=req.symbol,
            side=req.side,
            qty=req.qty,
            client_order_id=req.request_id,
            as_of=now,
            limit_price=req.limit_price,
            lot_size=req.lot_size,
            order_type="limit" if req.limit_price is not None else "market",
            deadline=deadline,
        )
        return asdict(result)
    if action == "cancel":
        return asdict(cancel(ledger, aid, req.order_id, now))
    if action == "hide":
        with ledger.transaction() as db:
            db.execute("UPDATE accounts SET hidden=? WHERE id=?", (req.hidden, aid))
            ledger.bump(aid)
        return _detail(ledger, aid)
    binding = prepare(prices, req.strategy_ref, now, deadline=deadline) if action == "attach" else None
    digest = encode(binding.identity if binding else [])
    with ledger.transaction() as db:
        prior = db.execute(
            "SELECT * FROM requests WHERE account_id=? AND kind=? AND request_id=?",
            (aid, action, req.request_id),
        ).fetchone()
        if prior:
            if prior["request_hash"] != digest:
                raise ValueError("request_id_conflict")
            return _detail(ledger, aid)
        if account["ledger_seq"] != ledger.account(aid)["ledger_seq"]:
            raise ValueError("retry_later")
        if db.execute(
            "SELECT 1 FROM orders WHERE account_id=? AND status IN ('open','cancel_pending')", (aid,)
        ).fetchone():
            raise ValueError("settle_or_cancel_orders_first")
        if binding:
            if db.execute(
                "SELECT 1 FROM fx_orders WHERE account_id=? AND status='pending'", (aid,)
            ).fetchone() or any(
                Decimal(r[0])
                for r in db.execute(
                    "SELECT amount FROM cash_balances WHERE account_id=? AND currency<>?",
                    (aid, account["base_currency"]),
                )
            ):
                raise ValueError("convert_to_base_before_binding")
            held = {r[0] for r in db.execute("SELECT symbol FROM positions WHERE account_id=?", (aid,))}
            if held and binding.strategy.source == SOURCE:
                raise ValueError("missing_inherited_position_history")
            if not held <= set(binding.strategy.symbols.values()):
                raise ValueError("held_symbols_outside_strategy")
            binding.apply(ledger, aid, now)
        else:
            db.execute(
                """UPDATE accounts SET mode='manual',binding_id=NULL,strategy_config=NULL,
                       strategy_interface=NULL,strategy_path=NULL,isolation_level=NULL WHERE id=?""",
                (aid,),
            )
            ledger.event(aid, now, "strategy", "detach", {})
            ledger.bump(aid)
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (aid, action, req.request_id, digest, aid))
    return _detail(ledger, aid)


def write(request: PaperAction, *, timeout=25):
    """Apply a simulation-only command using a trusted server clock.

    Args:
        request: Validated user command.
        timeout: Monotonic budget in seconds, or None for the CLI.

    Returns:
        Updated account, order result or progress of a settlement.
    """
    _check(request)
    now = datetime.now(UTC)
    deadline = monotonic() + timeout if timeout is not None else None
    root = get_runtime_root()
    path = root / "paper" / "paper.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with Ledger.open(path) as ledger:
        migrate(ledger, root / _LEGACY_DIRNAME / "accounts.db", now)
        return _apply(ledger, request, now, deadline)
