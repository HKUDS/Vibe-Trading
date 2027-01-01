"""Recompute pinned strategies against one settled balance in exchange event order."""

from contextlib import ExitStack, contextmanager
import csv
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from backtest.action_history import load_actions, native_bars
from backtest.engines.base import normalize_weights
from backtest.frozen import read_calendar_csv
from src.factors.portfolio import FIELDS, compute_portfolio
from src.factors.strategy_run import verify_portfolio
from src.paper.binding import Binding, _history, _store, _timeout
from src.paper.calendar import (
    HK_SETTLEMENT_VERSION, MARKETS, PROBES, READY_DELAY, US_SETTLEMENT_VERSION,
    next_session, sale_release, session,
)
from src.paper.corporate import receivables
from src.paper.fees import decimal, money
from src.paper.fx import _rates
from src.paper.ledger import Ledger, encode, fx_window, timestamp
from src.paper.prices import Instrument
from src.paper.settle import _process
from src.paper.strategy import Strategy, evaluate_strategy, read_binding
from src.research_lab.consolidation import _account
from src.utils.file_hash import file_sha256
from src.research_lab.provenance import evidence_json, _file


def settlement_lag(schedule, market, as_of):
    """Find the latest settlement rule effective on the trade date."""
    effective = max((day for day in schedule if day <= as_of.isoformat()), default=None)
    if not effective:
        raise ValueError(f"Missing settlement schedule for {market} on {as_of}")
    return schedule[effective]


class _Sleeve:
    def __init__(self, ledger, root, pin, allocation):
        market, unit, marks, _ = _account(root, pin)
        raw = _file(root, "run_card.json").read_bytes()
        if sha256(raw).hexdigest() != pin:
            raise ValueError("Shared account changed during replay")
        card = evidence_json(raw)
        hashes = {r["path"]: r["sha256"] for r in card["artifacts"]}

        def read(name):
            data = _file(root, name).read_bytes()
            if sha256(data).hexdigest() != hashes.get(name):
                raise ValueError(f"Unverified shared account input {name}")
            return data

        config = evidence_json(read("config.json"))
        source = read("code/signal_engine.py").decode()
        self.recipe = config.get("alpha_portfolio")
        if "alpha_portfolio" in config:
            verify_portfolio(config, source)
        else:
            from backtest.paper_replay import prepare_python_cash
            from backtest.strategy_replay import verify_runtime

            if "cash_execution" not in config:
                raise ValueError("Use a daily Python cash run with a verified policy")
            prepare_python_cash(config, source)
            config["_strategy_runtime"] = card.get("reproducibility", {}).get("strategy_runtime")
            verify_runtime(config, source)
            if config["cash_execution"] != card["cash_execution"]["policy"]:
                raise ValueError("Python cash policy differs from the pinned report")
        self.initial = money(decimal(config["initial_cash"]))
        self.market, self.unit, self.weight = market, unit, decimal(allocation)
        self.mark = Decimal(0)
        strategy = Strategy(source, encode(config))
        symbols = list(strategy.symbols.values())
        etfs = config["cash_execution"]["etfs"]
        instruments = tuple(Instrument(s, market, unit, None, s in etfs) for s in symbols)
        self.bars = native_bars({s: read_calendar_csv(read(f"artifacts/ohlcv_{s}.csv")) for s in symbols})
        self.bars.setdefault(PROBES[market], {day: None for day in marks})
        weights = read_calendar_csv(read("artifacts/target_positions.csv"))
        if set(weights.columns) != set(symbols) or list(weights.index.date) != sorted(marks):
            raise ValueError("Target grid does not match the pinned account")
        self.ledger = ledger
        self.db = self.ledger.connection
        opening = Binding(strategy, root.name, instruments, "builtin" if self.recipe else "historical", min(marks), {})
        self.sessions = [session(market, d) for d in sorted(marks)]
        if any(s is None for s in self.sessions):
            raise ValueError("Target on a nontrading day")
        for previous, current in zip(self.sessions, self.sessions[1:]):
            if next_session(market, previous.day + timedelta(days=1)).day != current.day:
                raise ValueError(f"Missing market session before {current.day}")
        start = self.sessions[0].commitment - timedelta(seconds=1)
        self.reference = {ts.date(): row.to_dict() for ts, row in weights.iterrows()}
        self.parameters = config.get("signal_parameters", {})
        request_id = "shared-" + market
        fresh = not self.db.execute(
            "SELECT 1 FROM requests WHERE kind='create' AND request_id=?", (request_id,)
        ).fetchone()
        self.aid = self.ledger.create(
            root.name, unit, 0, start, request_id=request_id, opening=opening, automatic=False
        )
        if fresh:
            load_actions(self.db, config)
        if read_binding(self.db, self.ledger.account(self.aid)).strategy.digest != strategy.digest:
            raise ValueError("Shared strategy differs from the pinned account")
        self.strategy = strategy
        self.targets = {
            date.fromisoformat(r["session_date"]): dict(r)
            for r in self.db.execute("SELECT * FROM strategy_targets WHERE account_id=?", (self.aid,))
        }

        for day, stored in self.targets.items():
            if day in self.reference and json.loads(stored["targets"])["weights"] != self.reference[day]:
                raise ValueError(f"Stored weights differ from frozen targets on {day}")

    def _alpha_weights(self, history):
        frames = {}
        for code, rows in history.items():
            frames[code] = pd.DataFrame(
                [[float(getattr(bar, field)) for field in FIELDS] for bar in rows.values()],
                index=pd.DatetimeIndex(rows.keys()), columns=FIELDS, dtype=float,
            )
        series, *_ = compute_portfolio(
            frames, self.recipe, **self.parameters, allow_empty=True, diagnostics=False,
        )
        return normalize_weights(pd.DataFrame(series).tail(1)).iloc[0].to_dict()

    def _decide(self, current):
        # Historical targets are an independent check. Custom code only runs
        # in the Paper child, never in the account or research process.
        day = current.day
        history = _history(self.db, self.bars, self.strategy.symbols.values(), day)
        if self.recipe:
            weights, level = self._alpha_weights(history), "builtin"
        else:
            weights, level = evaluate_strategy(self.strategy, history, day, _timeout(None))
        if weights != self.reference[day]:
            raise ValueError(f"Independent Paper weights differ from frozen targets for {self.market} on {day}")
        if day not in self.targets:
            _store(self.db, self.ledger.account(self.aid), self.strategy.digest, day, weights,
                   level, current.commitment)
            self.targets[day] = dict(self.db.execute(
                "SELECT * FROM strategy_targets WHERE account_id=? AND session_date=?", (self.aid, str(day))
            ).fetchone())

    def extend(self, through, now):
        """Append completed native sessions beyond the frozen strategy run.

        Args:
            through: Inclusive local session date.
            now: Knowledge cutoff for the Paper price service.
        """
        from src.paper.prices import Prices

        first = self.sessions[-1].day + timedelta(days=1)
        extra = []
        current = next_session(self.market, first)
        while current.day <= through:
            if current.closes + READY_DELAY > now:
                raise ValueError(f"Wait for completed {self.market} bars on {current.day}")
            extra.append(current)
            current = next_session(self.market, current.day + timedelta(days=1))
        if not extra:
            return
        portfolio = self.recipe or {}
        symbols = self.strategy.symbols.values()
        probe = PROBES[self.market]
        dates = {s.day for s in extra}
        needed = {s: {d for d in dates if str(d) < portfolio.get("retired", {}).get(s, "9999-12-31")} for s in symbols}
        needed[probe] = dates
        data = Prices(self.ledger).read({s: self.market for s in needed}, first, extra[-1].day, now, required=needed)
        for symbol, days in needed.items():
            if not days <= data[symbol].keys():
                raise ValueError(f"Missing completed Paper bars for {symbol}. Retry after data publication.")
            self.bars[symbol].update(data[symbol])
        self.sessions.extend(extra)
        for current in extra:
            day = current.day
            if day in self.targets:
                continue
            history = _history(self.db, self.bars, symbols, day)
            weights, level = evaluate_strategy(self.strategy, history, day, _timeout(None))
            with self.ledger.transaction() as db:
                _store(db, self.ledger.account(self.aid), self.strategy.digest, day, weights, level, now)
                self.targets[day] = dict(
                    db.execute(
                        "SELECT * FROM strategy_targets WHERE account_id=? AND session_date=?", (self.aid, str(day))
                    ).fetchone()
                )

    def process(self, phase, current, instant, available, budget, lag):
        """Settle one open or close against the currently spendable reserve.

        Args:
            phase: Opening or closing event.
            current: Exchange session.
            instant: UTC event timestamp.
            available: Spendable balance in local currency.
            budget: Portfolio value excluding this sleeve’s last mark, in local currency.
            lag: Settlement sessions for sale proceeds.

        Returns:
            Net settled cash change, receivables and executed fills.
        """
        ledger, aid, market = self.ledger, self.aid, self.market
        db = ledger.connection
        if phase == "open" and current.day in self.reference:
            self._decide(current)
        ledger.set_cash(aid, self.unit, available)
        # The allocation excludes this sleeve until enqueue has applied
        # ex-date events and marked current holdings at the native open.
        target = dict(self.targets[current.day], funding_other=budget - available,
                      funding_weight=self.weight, defer_sales=lag > 0)
        outcome = _process(
            ledger,
            ledger.account(aid),
            [market],
            [(instant, MARKETS.index(market), phase, current)],
            self.bars,
            instant,
            current.closes + READY_DELAY,
            False,
            None,
            {current.day: target},
        )
        if outcome.status != "settled":
            raise ValueError(f"Incomplete {market} settlement on {current.day}: {outcome.reason}")
        rows = [
            dict(r)
            for r in db.execute(
                """SELECT symbol,side,f.qty,f.price,f.fee FROM fills f JOIN orders o ON o.id=f.order_id
               WHERE f.account_id=? AND f.fill_instant=? ORDER BY side DESC,symbol""",
                (aid, timestamp(instant)),
            )
        ]
        proceeds = (
            sum(
                (money(decimal(r["price"]) * r["qty"] - decimal(r["fee"])) for r in rows if r["side"] == "sell"),
                Decimal(0),
            )
            if lag
            else Decimal(0)
        )
        delta = ledger.cash(aid, self.unit) - available - proceeds
        if available + delta < 0:
            raise ValueError("Unsettled proceeds used for an opening order")
        ledger.set_cash(aid, self.unit, Decimal(0))
        self.mark = Decimal(0)
        for symbol, qty in db.execute("SELECT symbol,qty FROM positions WHERE account_id=?", (aid,)):
            bar = self.bars[symbol].get(current.day)
            if bar is None:
                raise ValueError(f"Missing shared account mark for {symbol} on {current.day}")
            self.mark += qty * (bar.open if phase == "open" else bar.close)
        return delta, proceeds, rows


def advance_paper(request, source, root):
    """Advance a funded portfolio using the same journal as a historical study.

    Args:
        request: Validated account ID, funding policy, sources and cutoff.
        source: Authorized primary daily cash run.
        root: This job’s immutable evidence directory.

    Returns:
        Cumulative account summary including outstanding local proceeds.
    """
    from src.config.accessor import get_env_config
    from src.config.paths import get_runtime_root
    from src.research_lab.consolidation import read_accounts
    from src.tools.path_utils import FileRoots

    others = read_accounts(source, request.reporting, roots=FileRoots.from_config(get_env_config().api))
    runs = [(source, request.source_card_sha256), *others]
    folder = get_runtime_root() / "paper" / "funded"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (request.paper_id + ".sqlite3")
    if path.is_symlink() or folder.resolve().parent.parent != get_runtime_root().resolve():
        raise ValueError("Use an unredirected Paper directory")
    with Ledger.open(path) as ledger:
        result = shared_replay(
            root,
            runs,
            request.reporting,
            ledger=ledger,
            through=date.fromisoformat(request.through),
            fetch_fx=request.fetch_fx,
        )
    return dict(result, kind="shared_paper", paper_id=request.paper_id, source_card_sha256=runs[0][1])


def _closing_dividends(db, base, currencies, cursor, *, pending=(), unsettled=None):
    # Re-read the same closing cross even on a no-op restart, when no
    # sessions were processed and there is no in-memory quote.
    stamp, rates = _rates(db, currencies, cursor)
    if not rates:
        raise ValueError(f"Missing or stale common FX rates for {cursor.date()}")
    total = undated = Decimal(0)
    count = 0
    for unit, amount, payment in db.execute(
        """SELECT r.currency,r.amount,COALESCE(r.pay_date,d.pay_date)
           FROM dividend_receivables r LEFT JOIN dividend_dates d USING(symbol,ex_date)"""
    ):
        converted = decimal(amount) * rates[base] / rates[unit]
        total += converted
        if payment is None:
            undated += converted
            count += 1
    sales = sum((amount * rates[base] / rates[unit] for _, unit, amount in pending), Decimal(0))
    if unsettled is not None and money(sales + total) != money(unsettled):
        raise ValueError("Unreconciled shared Paper receivables. Restore the original ledger and rates.")
    return dict(pending_sales_base=float(money(sales)), quote_date=stamp,
                units_per_usd={unit: str(rate) for unit, rate in rates.items()},
                dividend_receivable_base=float(money(total)),
                undated_dividend_base=float(money(undated)), undated_dividend_count=count)


def _checkpoint(db):
    # A funded account owns its database. Bind the complete decision and
    # settlement history, including not-yet-executed targets, to the cursor.
    digest = sha256()
    for table in (
        "portfolio", "journal", "accounts", "strategy_versions", "strategy_targets",
        "events", "requests", "symbols", "bars", "corporate_events", "dividend_dates", "dividend_receivables",
        "cash_balances", "positions", "orders", "fills", "fx_rates", "stock_release", "withholdings",
        "fractional_cash", "nav", "nav_holdings", "nav_pending", "pending_rates",
    ):
        digest.update(table.encode())
        for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid"):
            digest.update(encode(list(row)).encode())
    return digest.hexdigest()


@contextmanager
def _journal_export(path):
    # Close the file before committing SQLite, then publish only on success.
    with NamedTemporaryFile("w", dir=path.parent, newline="", encoding="utf-8", delete=False) as stream:
        staged = Path(stream.name)
        try:
            yield stream
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def shared_replay(trial, runs, reporting, *, ledger=None, through=None, fetch_fx=False):
    """Fund multiple local ledgers from one base balance, without borrowing.

    Args:
        trial: Scenario output directory.
        runs: Ordered (directory, card hash) pairs.
        reporting: Closed FX crosses and explicit funding policy.
        ledger: Optional durable simulation store.
        through: Last local session to process.
        fetch_fx: Also load newly published Paper FX quotes.

    Returns:
        Summary and digest of the chronological funding journal.

    Raises:
        ValueError: Missing terms, inconsistent market evidence or a cash shortfall.
    """
    policy, base = reporting.shared_cash, reporting.base
    if len(policy.allocations) != len(runs):
        raise ValueError("Supply one allocation per account, primary first")
    path = trial / "consolidated.csv"
    spread = decimal(policy.fx_spread_bps) / 10000
    with ExitStack() as stack:
        ledger = ledger or stack.enter_context(Ledger.open(":memory:"))
        db = ledger.connection
        # Never publish partial extensions or bless an existing unsealed ledger.
        export = stack.enter_context(_journal_export(path))
        stack.enter_context(ledger.transaction())
        stack.callback(export.close)
        inputs = [base, policy.model_dump(), [pin for _, pin in runs], "opening-v2"]
        if any(policy.settlement_sessions.get("us", {}).values()):
            inputs.append(US_SETTLEMENT_VERSION)
        if any(policy.settlement_sessions.get("hk", {}).values()):
            inputs.append(HK_SETTLEMENT_VERSION)
        identity = encode(inputs)
        db.execute("CREATE TABLE IF NOT EXISTS portfolio (id INTEGER PRIMARY KEY, policy TEXT, state TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS journal (seq INTEGER PRIMARY KEY, entry TEXT)")
        prior = db.execute("SELECT value FROM meta WHERE key='funding_digest'").fetchone()
        if prior:
            if prior[0] != _checkpoint(db):
                raise ValueError("Funded ledger integrity mismatch. Restore a verified backup or replay under a new paper_id.")
        elif db.execute("SELECT 1 FROM portfolio UNION ALL SELECT 1 FROM accounts UNION ALL SELECT 1 FROM journal").fetchone():
            raise ValueError("Unsealed funded account. Preserve this ledger and replay under a new paper_id.")
        db.execute("INSERT OR IGNORE INTO portfolio VALUES (1,?,NULL)", (identity,))
        if db.execute("SELECT policy FROM portfolio").fetchone()[0] != identity:
            raise ValueError("Paper policy or source changed. Use the original request or a new paper_id.")
        accounts = [_Sleeve(ledger, *run, w) for run, w in zip(runs, policy.allocations, strict=True)]
        if len({s.market for s in accounts}) != len(accounts):
            raise ValueError("Use one portfolio per market to avoid double-counting liquidity")
        final_day = max(a.sessions[-1].day for a in accounts)
        for account in accounts:
            if next_session(account.market, account.sessions[-1].day + timedelta(days=1)).day <= final_day:
                raise ValueError("Provide shared accounts through the same final market session")
        now = datetime.now(UTC)
        if through:
            if through > now.date():
                raise ValueError("Cannot advance Paper into the future")
            for account in accounts:
                account.extend(through, now)
        quotes = {}
        if fetch_fx:
            from src.paper.fx import load_rates

            # Retrieve only the unsealed interval and never let a vendor
            # revision replace an existing rate or a supplied historical cross.
            previous = json.loads(db.execute("SELECT state FROM portfolio").fetchone()[0] or "{}")
            begin = (
                datetime.fromisoformat(previous["cursor"]) if previous else min(a.sessions[0].opens for a in accounts)
            )
            cutoff = min(now, datetime.combine(through, datetime.max.time(), UTC)) if through else now
            if begin.date() < cutoff.date() or not previous:
                with Ledger.open(":memory:") as scratch:
                    load_rates(scratch, {base, *(a.unit for a in accounts)}, begin - timedelta(days=10), cutoff, None)
                    for unit, day, rate in scratch.connection.execute("SELECT * FROM fx_rates"):
                        quotes[(unit, day)] = rate
        saved = json.loads(db.execute("SELECT state FROM portfolio").fetchone()[0] or "{}")
        for day, values in reporting.rates.items():
            for unit, value in values.items():
                if date.fromisoformat(day).isoformat() != day or value <= 0:
                    raise ValueError("Supply positive dated FX quotes")
                prior = db.execute("SELECT rate FROM fx_rates WHERE currency=? AND day=?", (unit, day)).fetchone()
                if prior and decimal(prior[0]) != decimal(value):
                    raise ValueError("FX history changed. Reconcile the original quote or use a new paper_id.")
                if not prior and saved and day <= saved["sealed_fx"]:
                    raise ValueError("Cannot backfill FX across settled sessions")
                db.execute("INSERT OR IGNORE INTO fx_rates VALUES(?,?,?)", (unit, day, str(value)))

        for (unit, day), rate in quotes.items():
            if not saved or day > saved["sealed_fx"]:
                db.execute("INSERT OR IGNORE INTO fx_rates VALUES(?,?,?)", (unit, day, rate))

        timeline = sorted(
            (instant, i, phase, current)
            for i, a in enumerate(accounts)
            for current in a.sessions
            if through is None or current.day <= through
            for phase, instant in (("open", current.opens), ("close", current.closes))
        )
        if not timeline or timeline[-1][0] + READY_DELAY > now and through:
            raise ValueError("Choose a completed session within the portfolio history")
        cash = initial = accounts[0].initial
        pending = []
        fx_cost = Decimal(0)
        fills = conversions = 0
        if saved:
            if saved["cursor"] > timeline[-1][0].isoformat():
                raise ValueError("Cannot rewind a settled Paper account")
            cash, fx_cost = decimal(saved["cash"]), decimal(saved["fx_cost"])
            fills, conversions = saved["fills"], saved["conversions"]
            for account, mark in zip(accounts, saved["marks"], strict=True):
                account.mark = decimal(mark)
            pending = [(datetime.fromisoformat(t), u, decimal(v)) for t, u, v in saved["pending"]]
            nav, receivable = decimal(saved["nav"]), decimal(saved["receivable"])
        writer = csv.writer(export)
        writer.writerow(
            [
                "instant",
                "market",
                "phase",
                "quote_date",
                "cash",
                "unsettled",
                "nav",
                "local_flow",
                "sale_pending",
                "due",
                "released",
                "fx_cost",
                "fills",
                "pending_sales_base",
                "dividend_receivable_base",
                "units_per_usd",
            ]
        )
        for (entry,) in db.execute("SELECT entry FROM journal ORDER BY seq"):
            saved_row = json.loads(entry)
            # Before the split was recorded, the account journal pinned only
            # the total. Never reconstruct old events using closing balances.
            if len(saved_row) == 13:
                saved_row.extend(["", "", ""])
            writer.writerow(saved_row)
        currencies = {base, *(a.unit for a in accounts)}
        for instant, i, phase, current in timeline:
            if saved and instant.isoformat() <= saved["cursor"]:
                continue
            account = accounts[i]
            schedule = policy.settlement_sessions.get(account.market, {})
            lag = settlement_lag(schedule, account.market, current.day)
            stamp, rates = _rates(db, currencies, instant)
            if not rates:
                raise ValueError(f"Missing or stale common FX rates for {instant.date()}")

            def convert(unit, value):
                return value * rates[base] / rates[unit]

            def sweep(unit, amount):
                nonlocal cash, fx_cost, conversions
                mid = convert(unit, amount)
                if unit != base and amount:
                    conversions += 1
                    executed = (mid - abs(mid) * spread).quantize(
                        Decimal("0.01"), rounding=ROUND_DOWN if mid >= 0 else ROUND_UP
                    )
                    fx_cost += mid - executed
                else:
                    executed = money(mid)
                cash += executed
                if cash < 0:
                    raise ValueError("Shared cash overdrawn")

            def unpaid(sleeve):
                return receivables(db, sleeve.aid).get(sleeve.unit, Decimal(0))

            def value():
                sales = sum((convert(u, v) for _, u, v in pending), Decimal(0))
                dividends = sum(convert(a.unit, unpaid(a)) for a in accounts)
                equity = cash + (sales + dividends) + sum(convert(a.unit, a.mark) for a in accounts)
                return equity, sales, dividends

            released = []
            while pending and pending[0][0] <= instant:
                _, unit, amount = pending.pop(0)
                sweep(unit, amount)
                released.append([unit, str(amount)])
            unit = account.unit
            rate = convert(unit, Decimal(1))
            available = (cash / (rate * (1 + spread if unit != base else 1))).quantize(
                Decimal("0.01"), rounding=ROUND_DOWN
            )
            budget = value()[0] / rate - account.mark - unpaid(account)
            delta, sale, rows = account.process(phase, current, instant, available, budget, lag)
            sweep(unit, delta)
            fills += len(rows)
            due = None
            if sale:
                due = sale_release(account.market, current, lag).opens
                pending.append((due, unit, sale))
                pending.sort()
            nav, sales, accrued = value()
            receivable = sales + accrued
            entry = [
                instant.isoformat(),
                account.market,
                phase,
                stamp,
                cash,
                money(receivable),
                money(nav),
                delta,
                sale,
                due,
                encode(released),
                money(fx_cost),
                encode(rows),
                money(sales),
                money(accrued),
                encode(rates),
            ]
            writer.writerow(entry)
            db.execute(
                "INSERT INTO journal(entry) VALUES(?)", (encode([str(x) if x is not None else "" for x in entry]),)
            )
        cursor = timeline[-1][0]
        dividends = _closing_dividends(db, base, currencies, cursor, pending=pending, unsettled=receivable)
        state = dict(
            cursor=cursor.isoformat(),
            sealed_fx=str(fx_window(cursor.date())[1]),
            cash=str(cash),
            fx_cost=str(fx_cost),
            fills=fills,
            conversions=conversions,
            nav=str(nav),
            receivable=str(receivable),
            marks=[str(a.mark) for a in accounts],
            pending=[[t.isoformat(), u, str(v)] for t, u, v in pending],
        )
        db.execute("UPDATE portfolio SET state=?", (encode(state),))
        db.execute("INSERT OR REPLACE INTO meta VALUES('funding_digest', ?)", (_checkpoint(db),))
        positions = {s: q for s, q in db.execute("SELECT symbol,sum(qty) FROM positions GROUP BY symbol")}
    return dict(
        cursor=state["cursor"],
        positions=positions,
        pending=state["pending"],
        mode="shared_cash",
        base=base,
        opening=float(initial),
        closing=float(money(nav)),
        start=str(timeline[0][0].date()),
        end=str(timeline[-1][0].date()),
        fills=fills,
        settled_cash=float(cash),
        unsettled=float(money(receivable)),
        **dividends,
        fx_cost=float(money(fx_cost)),
        conversions=conversions,
        total_return=float(nav / initial - 1),
        account_pins=[pin for _, pin in runs],
        sha256=file_sha256(path),
    )
