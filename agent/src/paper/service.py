"""Shared, sandbox-only service for user-facing paper account operations."""

from contextlib import closing
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.config.paths import get_runtime_root

from .binding import account_closes, first_strategy_session, prepare
from .fees import decimal
from .ledger import OTHER_BASKET_DATES_SQL, Ledger, checked_decision, applied_flows, basket_conflict, closing_balance, closing_marks_sql, encode, pending_dates, timestamp
from .migration import migrate
from .orders import cancel, submit
from .personal import SOURCE
from .prices import Prices, lookup, normalize
from .calendar import local_day, next_session, session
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
    interval: str = "1D"

    @property
    def identity(self):
        return [
            self.start,
            [p.model_dump() for p, _ in self.positions],
            self.binding.identity if self.binding else None,
            *([self.interval] if self.interval != "1D" else []),
        ]

    def apply(self, ledger, aid, now):
        db = ledger.connection
        account = ledger.account(aid)
        initial = json.loads(account["initial_state"])
        if self.interval != "1D":
            initial["interval"] = self.interval
        for pos, item in self.positions:
            db.execute(
                "INSERT OR IGNORE INTO symbols VALUES(?,?,?,?,?)",
                (item.symbol, item.market, item.currency, item.listing_date.isoformat() if item.listing_date else None, int(item.is_etf)),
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


class Snapshot(BaseModel):
    """Opening inventory in one currency, without ownership of a saved ledger."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    cash: Decimal = Field(ge=0, max_digits=18, decimal_places=2)
    positions: list[OpeningPosition] = Field(max_length=200)


class PaperAction(BaseModel):
    """One bounded request. Timestamps and execution provenance are server-owned."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    action: Literal["simulate", "reconcile", "create", "order", "cancel", "settle", "attach", "detach", "hide", "fx"]
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    label: str | None = Field(default=None, min_length=1, max_length=80)
    base_currency: Literal["USD", "HKD", "CNY"] | None = None
    from_ccy: Literal["CNY", "HKD", "USD"] | None = None
    to_ccy: Literal["CNY", "HKD", "USD"] | None = None
    cash: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    interval: Literal["1D", "5m"] | None = None
    snapshot: Snapshot | None = None
    simulation: dict | None = None
    account_state: dict | None = None
    result: dict | None = None
    positions: list[OpeningPosition] | None = Field(default=None, max_length=200)
    automatic: bool | None = None
    start: Literal["today", "next_session"] | None = None
    strategy_ref: str | None = Field(default=None, min_length=1)
    report_sha256: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    symbol: str | None = Field(default=None, min_length=1, max_length=64)
    side: Literal["buy", "sell"] | None = None
    qty: int | None = Field(default=None, gt=0, strict=True)
    limit_price: Decimal | None = Field(default=None, gt=0)
    lot_size: int | None = Field(default=None, gt=0, strict=True)
    order_id: str | None = Field(default=None, min_length=1)
    hidden: bool | None = None


def _closing_series(db, aid, flows, base, *, page=None):
    """Validate closes in chronological order or page backward over all dated gaps."""
    shadow = db.execute("SELECT 1 FROM shadow_links WHERE account_id=?", (aid,)).fetchone() is not None
    pending = pending_dates(db, aid)
    expected, through = account_closes(db, aid, sum(page) if page else None)
    days = pending | flows.keys() | expected
    query = f"SELECT n.*, {closing_marks_sql(db)} AS closing_marks FROM nav n WHERE n.account_id=?"
    params = (aid,)
    if page is not None:
        # Page the union before loading holdings. A pending close may replace a
        # saved valuation, and a transfer can precede either kind of NAV row.
        limit, offset = page
        # The first offset + limit rows of each source cover the combined page.
        dates = db.execute(
            "SELECT date FROM nav WHERE account_id=? ORDER BY date DESC LIMIT ?",
            (aid, min(offset + limit, 2**63 - 1)),
        )
        days.update(r[0] for r in dates)
        days = set(sorted(days, reverse=True)[offset:offset + limit])
        if not days:
            return []
        query += " AND n.date IN (" + ",".join("?" for _ in days) + ")"
        params += tuple(days)
    rows = {}
    for saved in db.execute(query, params):
        day = saved["date"]
        if day in pending or saved["provisional"] or (day in expected and saved["isolation_level"] is None):
            days.add(day)
            continue
        row = dict(saved)
        row.pop("closing_marks")
        rows[day] = row
        if row["hindsight"]:
            continue
        try:
            if through is not None and day > through:
                raise ValueError("Close beyond Paper settlement")
            if day in flows:
                decimal(flows[day])
            nav, _, invested = closing_balance(saved, base=base, disclosure=row, exact_marks=shadow)
            if shadow and nav != decimal(saved["nav_base"]):
                row.update(nav_base=str(nav), market_value_base=str(invested))
        except (ValueError, TypeError, ArithmeticError):
            row.update(gap="invalid", nav_base=None, cash_base=None, market_value_base=None, fx=None)
    for day in days - rows.keys():
        rows[day] = {
            "account_id": aid, "date": day, "provisional": 1, "hindsight": 0, "isolation_level": None,
            "gap": "pending", "nav_base": None, "cash_base": None, "market_value_base": None,
        }
    return [rows[day] for day in sorted(rows, reverse=page is not None)]


def _performance(rows, flows, *, drawdowns=None):
    from src.portfolio.journal_returns import JournalReturns

    returns = JournalReturns()
    previous = None
    count = 0
    for row in rows:
        if row["hindsight"] and previous is None:
            continue
        reason = row.get("gap") or ("pending" if row.get("provisional") else None)
        if row["hindsight"]:
            reason = "excluded"
        if not reason and previous is not None:
            previous += decimal(flows.get(row["date"], 0))
            try:
                returns.append(row["date"], previous, Decimal(row["nav_base"]))
                if previous and drawdowns is not None:
                    drawdowns[row["date"]] = returns.current_drawdown
            except ValueError:
                reason = "nonpositive_base"
            count += 1
        if reason:
            return {"total_return": None, "max_drawdown": None, "return_periods": 0,
                    "gap": {"date": row["date"], "reason": reason}}
        previous = Decimal(row["nav_base"])
    summary = returns.summary()
    return {
        "total_return": summary["twr"] if count else None,
        "max_drawdown": summary["max_drawdown"] if count else None,
        "return_periods": count,
        **({"periods": summary["return_periods"]} if "return_periods" in summary else {}),
    }


def binding_performance(db, account, binding) -> dict[str, str | list[dict]]:
    """Calculate close-to-close Paper performance for a verified binding.

    Args:
        db: Read transaction containing the strategy and ledger.
        account: Account row for the active strategy binding.
        binding: Verified strategy version and attachment timestamp.

    Returns:
        Decimal fraction strings or dated periods and a start date, or the first blocking
        date and reason. Fewer than two closes have no measured return.
    """
    from backtest.engines._market_hooks import strip_local_prefix

    aid = account["id"]
    config = binding.strategy.config
    market = normalize(strip_local_prefix(config["codes"][0]))[1]
    cursor = datetime.fromisoformat(account["cursor_utc"])
    pending = pending_dates(db, aid)
    flows = applied_flows(db, aid)
    shadow = db.execute("SELECT 1 FROM shadow_links WHERE account_id=?", (aid,)).fetchone() is not None
    rows = []
    symbols = set(binding.strategy.symbols.values())
    expected = first_strategy_session(market, datetime.fromisoformat(binding.stored_at))

    def gap(day, reason):
        return {"performance_gap": reason, "performance_gap_date": day}

    conflict = basket_conflict(db, account, market)
    targets = db.cursor()
    targets.row_factory = sqlite3.Row
    for row in targets.execute(
        f"""SELECT t.session_date AS date, t.targets, n.nav_base, n.cash_base, n.market_value_base, n.fx,
                  {closing_marks_sql(db)} AS closing_marks,
                  n.hindsight, n.provisional, n.isolation_level,
                  t.session_date IN ({OTHER_BASKET_DATES_SQL}) AS other_binding
           FROM strategy_targets t LEFT JOIN nav n ON n.account_id=t.account_id AND n.date=t.session_date
           WHERE t.account_id=? AND t.binding_id=? ORDER BY t.session_date""", (aid, account["binding_id"]) * 2
    ):
        day = row["date"]
        current = session(market, date.fromisoformat(day))
        if current is None:
            return gap(day, "excluded")
        # A target can be prepared before the next close, including at attachment.
        if row["nav_base"] is None and day not in pending and current.closes > cursor:
            break
        if current.day != expected.day:
            if current.day < expected.day:
                return gap(day, "excluded")
            return gap(expected.day.isoformat(), "missing")
        if day in pending or row["provisional"]:
            return gap(day, "pending")
        if row["nav_base"] is None:
            return gap(day, "missing")
        if current.closes > cursor:
            return gap(day, "invalid")
        if conflict and conflict[0] <= day:
            if conflict[1] == "version":
                return {"basket_version_gap": conflict[0]}
            return gap(conflict[0], "invalid")
        if row["hindsight"] or row["isolation_level"] is None or row["other_binding"]:
            return gap(day, "excluded")
        try:
            checked_decision(row["targets"], account["strategy_interface"], isolation=row["isolation_level"], symbols=symbols)
            if day in flows:
                decimal(flows[day])
            nav, _, _ = closing_balance(row, base=account["base_currency"], exact_marks=shadow)
        except (ArithmeticError, ValueError, TypeError):
            return gap(day, "invalid")
        rows.append(dict(date=day, nav_base=nav, hindsight=False))
        expected = next_session(market, current.day + timedelta(days=1))
    if expected.closes <= cursor:
        return gap(expected.day.isoformat(), "missing")
    if len(rows) < 2:
        return {}
    report = _performance(rows, flows)
    if issue := report.get("gap"):
        return gap(issue["date"], issue["reason"])
    if periods := report.get("periods"):
        return {"performance_start": rows[0]["date"], "paper_periods": periods}
    return {"performance_start": rows[0]["date"], "paper_return": str(report["total_return"]),
            "paper_drawdown": str(report["max_drawdown"])}


def _binding_terms(db, account):
    """Read the first bound decision without running strategy code or advancing settlement."""
    from .fees import effective_terms
    from .strategy import read_binding

    try:
        binding = read_binding(db, account)
        if not binding.receipt.get("execution_sha256"):
            return {"status": "unverified"}
        row = db.execute(
            """SELECT session_date,fee_params FROM strategy_targets
               WHERE account_id=? AND binding_id=? ORDER BY session_date LIMIT 1""",
            (account["id"], account["binding_id"]),
        ).fetchone()
        if not row:
            return {"status": "pending"}
        differences = binding.strategy.differences
        day = date.fromisoformat(row[0])
        market = differences["market"]
        params = json.loads(row[1])
        rates = effective_terms(params, market, day)
        return dict(status="verified", first_session=row[0], market=market, schedule=params["schedule"],
                    price_basis=differences["paper_source"], slippage_bps=10000 * differences["paper_slippage"],
                    rates={key: str(value) for key, value in rates.items()},
                    report_sha256=binding.receipt.get("report_sha256"),
                    execution_sha256=binding.receipt["execution_sha256"])
    except (TypeError, KeyError, ValueError, OSError, RuntimeError):
        return {"status": "unverified"}


def _detail(ledger, aid):
    account = dict(ledger.account(aid))
    db = ledger.connection
    if account["mode"] == "strategy" and account["binding_id"]:
        account["binding_terms"] = _binding_terms(db, account)
    account["interval"] = json.loads(account["initial_state"]).get("interval", "1D")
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
            """SELECT f.*,o.symbol,o.side,s.currency FROM fills f JOIN orders o ON o.id=f.order_id
           LEFT JOIN symbols s ON s.symbol=o.symbol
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
    from src.personal.comparison import compare

    account["comparison"] = compare(ledger, aid)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_reports'").fetchone():
        daily = db.execute("SELECT report FROM daily_reports WHERE account_id=?", (aid,)).fetchone()
        if daily:
            account["daily"] = json.loads(daily[0])
    flows = applied_flows(db, aid)
    nav = _closing_series(db, aid, flows, account["base_currency"])
    # History pages cannot infer the peak before their first observation.
    # Keep NAV rows identical across views and expose the full-run calculation separately.
    drawdowns = {}
    account["report"] = _performance(nav, flows, drawdowns=drawdowns)
    account["nav"] = nav[-250:]
    account["drawdowns"] = {r["date"]: drawdowns[r["date"]] for r in account["nav"] if r["date"] in drawdowns}
    return account


def _query(ledger, action, aid, include_hidden, offset, limit):
    db = ledger.connection
    if action == "list":
        return [
            dict(r)
            for r in db.execute(
                """SELECT id,label,base_currency,mode,hidden,created_at,cursor_utc,legacy_market,ledger_seq,
               COALESCE(json_extract(initial_state,'$.interval'),'1D') AS interval,
               EXISTS(SELECT 1 FROM shadow_links WHERE account_id=accounts.id) AS shadow
               FROM accounts WHERE hidden=0 OR ? ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",
                (include_hidden, limit, offset),
            )
        ]
    if not aid:
        raise ValueError("account_id required")
    if action == "show":
        return _detail(ledger, aid)
    if action == "history":
        account = ledger.account(aid)
        return _closing_series(db, aid, applied_flows(db, aid), account["base_currency"],
                               page=(limit, offset))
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
    if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 500 or offset < 0:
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
        "simulate": ("simulation",),
        "reconcile": ("account_state", "result"),
        "fx": ("account_id", "request_id", "cash", "from_ccy", "to_ccy"),
        "create": ("label", "cash", "base_currency", "request_id"),
        "order": ("account_id", "symbol", "side", "qty", "request_id"),
        "cancel": ("account_id", "order_id"),
        "settle": ("account_id",),
        "attach": ("account_id", "strategy_ref", "request_id"),
        "detach": ("account_id", "request_id"),
        "hide": ("account_id", "hidden"),
    }[req.action]
    extra = {"create": ("strategy_ref", "positions", "start", "automatic", "interval"), "order": ("limit_price", "lot_size")}.get(
        req.action, ()
    )
    if req.report_sha256 is not None and req.action in ("create", "attach"):
        if not req.strategy_ref:
            raise ValueError("report_sha256 requires strategy_ref")
        extra += ("report_sha256",)
    missing = [k for k in required if getattr(req, k) is None]
    if missing:
        raise ValueError("Missing: " + ", ".join(missing))
    unexpected = set(req.model_dump(exclude_none=True)) - set(required + extra) - {"action"}
    if unexpected:
        raise ValueError("Unexpected: " + ", ".join(sorted(unexpected)))


def _verify_trial(binding, pin):
    # Re-read after slow price and metadata lookups, outside the ledger write lock.
    from .strategy import _load_run_with_report

    error = "Strategy or report changed after trial. Review the run and retry."
    try:
        current, report = _load_run_with_report(binding.run, **pin)
    except (OSError, ValueError, SyntaxError, TypeError, KeyError, RuntimeError, AttributeError) as exc:
        raise ValueError(error) from exc
    if (current.digest, report) != (binding.strategy.digest, binding.report_sha256):
        raise ValueError(error)


def _apply(ledger, req, now, deadline):
    from backtest.engines._market_hooks import strip_local_prefix

    prices = Prices(ledger)
    aid = req.account_id
    action = req.action
    pin = {"report_sha256": req.report_sha256} if req.report_sha256 else {}
    if action == "create":
        from .matching.data_5m import MAX_FIVE_MINUTE_SYMBOLS, is_supported_five_minute_symbol

        if req.interval == "5m" and req.base_currency != "CNY":
            raise ValueError("five_minute_requires_cny")
        binding = prepare(prices, req.strategy_ref, now, deadline=deadline, **pin) if req.strategy_ref else None
        if binding and req.interval == "5m" and len(binding.strategy.symbols) > MAX_FIVE_MINUTE_SYMBOLS:
            raise ValueError("five_minute_symbol_limit")
        if binding and req.interval == "5m" and not all(
            is_supported_five_minute_symbol(code) for code in binding.strategy.symbols.values()
        ):
            raise ValueError("unsupported_five_minute_strategy")
        inventory = {}
        for pos in req.positions or []:
            symbol, market = normalize(pos.symbol)
            if req.interval == "5m" and not is_supported_five_minute_symbol(symbol):
                raise ValueError("unsupported_five_minute_symbol")
            if symbol in inventory:
                raise ValueError("duplicate_position")
            if binding and symbol not in binding.strategy.symbols.values():
                raise ValueError("held_symbols_outside_strategy")
            item = lookup(symbol, market, deadline)
            if item.currency != req.base_currency:
                raise ValueError("opening_currency_mismatch")
            inventory[symbol] = (pos, item)
        if binding:
            _verify_trial(binding, pin)
        opening = _Opening(list(inventory.values()), binding, req.start or "today", req.interval or "1D")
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
    intraday = json.loads(account["initial_state"]).get("interval") == "5m"
    if intraday and action == "fx":
        raise ValueError("five_minute_requires_cny")
    replacement = None
    if action in ("attach", "detach") and account["mode"] == "strategy":
        if action == "attach":
            # Validate the replacement before advancing the current strategy.
            from .strategy import _load_run_with_report

            replacement = _load_run_with_report(req.strategy_ref, **pin)
        status = settle(ledger, prices, aid, now, deadline=deadline)
        if status.status != "settled":
            return {**asdict(status), "cursor_utc": status.cursor_utc.isoformat(), "account_id": aid}
        account = ledger.account(aid)

        market = normalize(strip_local_prefix(json.loads(account["strategy_config"])["codes"][0]))[1]
        current = session(market, local_day(market, now))
        if current and current.commitment <= now < current.opens:
            raise ValueError("wait_for_settlement")
    if action in ("settle", "order", "fx"):
        status = settle(ledger, prices, aid, now, deadline=deadline)
        # Today's opening inventory waits for closing data. Keep that cursor
        # intact while accepting manual orders for the remaining full bars.
        waiting_for_close = (
            intraday and action == "order" and account["mode"] == "manual"
            and status.status == "pending_settlement" and status.market == "cn_a"
            and status.reason == "not_ready"
            and (today := session("cn_a", local_day("cn_a", now))) is not None
            and status.cursor_utc == today.opens and now < today.closes
        )
        if action == "settle" or (status.status != "settled" and not waiting_for_close):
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
    binding = prepare(prices, req.strategy_ref, now, deadline=deadline, **pin) if action == "attach" else None
    if replacement and (binding.strategy.digest, binding.report_sha256) != (replacement[0].digest, replacement[1]):
        raise ValueError("Strategy or report changed during settlement. Review the replacement and retry.")
    if intraday and binding:
        from .matching.data_5m import MAX_FIVE_MINUTE_SYMBOLS, is_supported_five_minute_symbol

        if len(binding.strategy.symbols) > MAX_FIVE_MINUTE_SYMBOLS:
            raise ValueError("five_minute_symbol_limit")
        if not all(is_supported_five_minute_symbol(code) for code in binding.strategy.symbols.values()):
            raise ValueError("unsupported_five_minute_strategy")
    if binding:
        _verify_trial(binding, pin)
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
    if request.snapshot is not None:
        if request.action != "create" or request.cash is not None or request.positions is not None:
            raise ValueError("snapshot_requires_new_account_without_cash_or_positions")
        request = request.model_copy(update={
            "cash": request.snapshot.cash, "positions": request.snapshot.positions, "snapshot": None,
        })
    _check(request)
    if request.action == "simulate":
        from .matching.simulation import simulate

        payload = {"account_id": "preview", **request.simulation}
        if payload.get("interval") == "1D":
            payload["interval"] = "1d"
        if payload.get("interval") == "5m" and payload.get("fill_model") is None:
            payload["fill_model"] = "volume_share"
        result = json.loads(simulate(payload))
        if result.get("status") != "error":
            result["tool"] = "paper_trade"
        return result
    if request.action == "reconcile":
        from .matching.reconcile import reconcile_document

        try:
            return reconcile_document(request.account_state, request.result)
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            return {"status": "error", "tool": "paper_trade", "error": str(exc)}
    now = datetime.now(UTC)
    deadline = monotonic() + timeout if timeout is not None else None
    root = get_runtime_root()
    path = root / "paper" / "paper.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with Ledger.open(path) as ledger:
        migrate(ledger, root / _LEGACY_DIRNAME / "accounts.db", now)
        return _apply(ledger, request, now, deadline)
