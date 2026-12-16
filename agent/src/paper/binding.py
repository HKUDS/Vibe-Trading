"""Bind a verified daily run and persist each session's decision before execution."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

from src.research_lab.provenance import evidence_json

from .personal import SOURCE, observations
from .calendar import close_date_bound, local_day, next_session, session
from .corporate import require_actions
from .fees import decimal, schedule_defaults, snapshot
from .ledger import Ledger, checked_decision, encode, timestamp
from .prices import Instrument, Prices, last_completed_day, lookup, normalize
from .strategy import Strategy, _load_run_with_report, evaluate_strategy, execution_terms


@dataclass(frozen=True)
class Binding:
    """Prepared strategy inputs for an atomic account setup."""

    strategy: Strategy
    run: str
    instruments: tuple[Instrument, ...]
    level: str
    first_day: date
    targets: dict
    report_sha256: str | None = None

    @property
    def identity(self):
        """Identify a creation request independently of its processing time."""
        return [self.run, self.strategy.digest] + ([self.report_sha256] if self.report_sha256 else [])

    @property
    def differences(self) -> dict:
        """Describe the simulation conventions that differ from the source run."""
        return self.strategy.differences

    def apply(self, ledger: Ledger, account_id: str, as_of: datetime):
        """Persist the source and its first decision inside the account transaction.

        Args:
            ledger: Active store.
            account_id: Destination account.
            as_of: Version commitment time.

        Raises:
            ValueError: Unsupported account currency or conflicting instrument.
        """
        db = ledger.connection
        account = ledger.account(account_id)
        if "cash_execution" in self.strategy.config:
            if account["fee_schedule"] != "engine":
                raise ValueError("Alpha portfolios require the engine fee schedule")
            etfs = set(self.strategy.config["cash_execution"]["etfs"])
            if any(item.is_etf != (item.symbol in etfs) for item in self.instruments):
                raise ValueError("ETF metadata differs from the historical strategy")
        for item in self.instruments:
            if item.currency != account["base_currency"]:
                raise ValueError("strategy_currency_mismatch")
            db.execute(
                "INSERT OR IGNORE INTO symbols VALUES (?,?,?,?,?)",
                (
                    item.symbol,
                    item.market,
                    item.currency,
                    item.listing_date.isoformat() if item.listing_date else None,
                    int(item.is_etf),
                ),
            )
            existing = db.execute("SELECT * FROM symbols WHERE symbol=?", (item.symbol,)).fetchone()
            if (existing["market"], existing["currency"], existing["is_etf"], existing["listing_date"]) != (
                item.market, item.currency, int(item.is_etf), item.listing_date.isoformat() if item.listing_date else None,
            ):
                raise ValueError("instrument_identity_changed")
        market = self.instruments[0].market
        overrides = evidence_json(account["fee_overrides"])
        config = self.strategy.config
        overrides[market] = {
            k: str(decimal(config[k]))
            for k, value in schedule_defaults("engine", market).items()
            if k in config and decimal(config[k]) != decimal(value)
        }
        snapshot(account["fee_schedule"], market, overrides[market])
        lots = evidence_json(account["hk_lot_sizes"])
        for code, lot in (config.get("hk_lot_sizes") or {}).items():
            if type(lot) is not int or lot <= 0:
                raise ValueError("invalid_hk_lot_size")
            symbol, venue = normalize(code if code.upper().endswith(".HK") else code + ".HK")
            if venue != "hk":
                raise ValueError("invalid_hk_lot_size")
            lots[symbol] = lot
        db.execute(
            "UPDATE accounts SET fee_overrides=?,hk_lot_sizes=? WHERE id=?",
            (encode(overrides), encode(lots), account_id),
        )
        key = uuid4().hex
        stamp = timestamp(as_of)
        db.execute(
            """UPDATE accounts SET mode='strategy',binding_id=?,strategy_path=?,
                      strategy_interface=?,strategy_config=?,isolation_level=? WHERE id=?""",
            (
                key,
                self.run,
                self.strategy.interface,
                self.strategy.config_json,
                self.level,
                account_id,
            ),
        )
        db.execute(
            "INSERT INTO strategy_versions VALUES (?,?,?,?,?,?)",
            (account_id, key, self.strategy.digest, self.strategy.source, stamp, stamp),
        )
        execution, _ = execution_terms(db, ledger.account(account_id), self.strategy)
        # A dropped receipt field must not silently downgrade a new binding to legacy.
        db.execute("INSERT INTO meta(key,value) VALUES(?,?)", ("execution:" + key, execution))
        ledger.event(
            account_id,
            as_of,
            "strategy",
            "attach",
            {
                "version": self.strategy.digest,
                "binding_id": key,
                # Null means there was no report. Absence of both fields
                # belongs to older ledgers. Do not expose a local path.
                "report_sha256": self.report_sha256,
                "run_ref_sha256": sha256(self.run.encode()).hexdigest(),
                "execution_sha256": execution,
                "source": "paper_raw",
                "differences": self.differences,
            },
        )
        if (
            self.targets
            and self.first_day
            == next_session(market, last_completed_day(market, as_of) + timedelta(days=1)).day
        ):
            _store(
                db,
                ledger.account(account_id),
                self.strategy.digest,
                self.first_day,
                self.targets,
                self.level,
                as_of,
            )
        ledger.bump(account_id)


def _store(db, account, digest, day, targets, level, as_of):
    from backtest.engines._market_hooks import strip_local_prefix

    personal = account["strategy_interface"] == "personal"
    market = normalize(strip_local_prefix(evidence_json(account["strategy_config"])["codes"][0]))[1]
    field = (
        "orders" if account["strategy_interface"] == "orders" else "observation" if personal else "weights"
    )
    payload = {"isolation": level, field: targets}
    params = snapshot(account["fee_schedule"], market, evidence_json(account["fee_overrides"]).get(market, {}))
    db.execute(
        """INSERT OR IGNORE INTO strategy_targets VALUES (?,?,?,?,?,?,?)""",
        (
            account["id"],
            account["binding_id"],
            digest,
            day.isoformat(),
            encode(payload),
            timestamp(as_of),
            encode(params),
        ),
    )


def _begin(config, day, market):
    if "start_date" in config:
        # The backtest includes warmup inside its requested price range.
        # Extending the left edge changes expanding statistics in Paper.
        return date.fromisoformat(config["start_date"][:10])
    warmup = config.get("warmup_bars") or 250
    cursor = day
    while warmup > 0 and cursor > date(2005, 1, 4):
        cursor -= timedelta(days=1)
        if session(market, cursor):
            warmup -= 1
    return cursor


def _history(db, data, symbols, day):
    from dataclasses import replace

    result = {}
    for symbol in symbols:
        series = {d: bar for d, bar in data[symbol].items() if d < day}
        # Only actions already effective at the signal date can affect its inputs.
        for event in db.execute(
            """SELECT * FROM corporate_events WHERE symbol=? AND ex_date<?
                                   ORDER BY ex_date""",
            (symbol, day.isoformat()),
        ):
            ex = date.fromisoformat(event["ex_date"])
            earlier = [d for d in series if d < ex]
            if not earlier:
                continue
            prior = series[max(earlier)].close
            factor = (prior - Decimal(event["cash_per_share"])) / (prior * Decimal(event["ratio"]))
            if factor <= 0:
                raise ValueError("invalid_corporate_action")
            for d in earlier:
                bar = series[d]
                series[d] = replace(
                    bar,
                    open=bar.open * factor,
                    high=bar.high * factor,
                    low=bar.low * factor,
                    close=bar.close * factor,
                    volume=bar.volume * Decimal(event["ratio"]),
                )
        result[symbol] = series
    return result


def _timeout(deadline):
    if deadline is None:
        return 60
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("paper_strategy_time_budget")
    return remaining


def _personal(strategy, history, day):
    import pandas as pd

    frames = {}
    for c, bars in history.items():
        frame = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp(d),
                    **{k: float(getattr(b, k)) for k in ("open", "high", "low", "close", "volume")},
                }
                for d, b in sorted(bars.items())
            ]
        )
        if frame.empty:
            raise ValueError("missing_personal_history")
        frames[c] = frame.set_index("date")
    return observations(strategy.config["signal_parameters"]["model"], frames, [day])[day]


def _add_sessions(expected, market, attached, through, limit):
    first = first_strategy_session(market, datetime.fromisoformat(attached)).day
    day = close_date_bound(market, through)
    while day >= first and (limit is None or len(expected) < limit):
        current = session(market, day)
        if current and current.closes <= through:
            expected.add(day.isoformat())
        day -= timedelta(days=1)


def account_closes(db, aid, limit=None):
    """Collect elapsed strategy sessions across replacements and detachments.

    Args:
        db: Paper ledger in a read transaction.
        aid: Account identifier.
        limit: Maximum number of latest exchange sessions, or all sessions.

    Returns:
        Expected dates across bindings and the current settlement bound.
    """
    from .prices import _CURRENCIES

    expected, bound = strategy_closes(db, aid, limit)
    if limit is not None and len(expected) >= limit:
        return expected, bound
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
        return expected, bound
    # Binding.apply requires all instruments to share the account currency.
    # Detached accounts no longer store a strategy config. Only infer a
    # calendar when there is a unique market for that currency.
    currency, cursor = db.execute("SELECT base_currency,cursor_utc FROM accounts WHERE id=?", (aid,)).fetchone()
    markets = [key for key, value in _CURRENCIES.items() if value == currency]
    if len(markets) != 1:
        return expected, bound
    # Each replacement or detach ends the preceding attachment. Never
    # extend a detached interval through subsequent manual activity.
    end = None
    for stamp, code, detail in db.execute(
        """SELECT instant,code,detail FROM events WHERE account_id=? AND kind='strategy'
           AND code IN ('attach','detach') ORDER BY id DESC""", (aid,)
    ):
        try:
            if code == "attach" and end is not None:
                receipt = evidence_json(detail)
                version = db.execute(
                    """SELECT sha256,stored_at_utc,effective_from_utc FROM strategy_versions
                       WHERE account_id=? AND binding_id=?""", (aid, receipt["binding_id"])
                ).fetchmany(2)
                if len(version) == 1 and tuple(version[0]) == (receipt["version"], stamp, stamp):
                    _add_sessions(expected, markets[0], stamp, min(end, datetime.fromisoformat(cursor)), limit)
                    if limit is not None and len(expected) >= limit:
                        break
            end = datetime.fromisoformat(stamp)
        except (KeyError, TypeError, ValueError, OverflowError):
            break
    return expected, bound


def strategy_closes(db, aid, limit=None, *, binding_id=None):
    """Find elapsed closes even when both decision and valuation rows were lost.

    Args:
        db: Paper ledger in a read transaction.
        aid: Account identifier.
        limit: Maximum number of latest exchange sessions, or all since attachment.
        binding_id: Specific attachment for historical review, defaulting to the active one.

    Returns:
        Expected session dates and the inclusive settlement date bound. Manual
        accounts have no bound. An unreadable strategy clock permits no closes.
    """

    # Account balances remain independent of research artifacts. Only use
    # the ledger's attachment clock, never today's date or the original run.
    from backtest.engines._market_hooks import strip_local_prefix

    account = db.execute(
        """SELECT a.cursor_utc, a.strategy_config,
                  (SELECT CASE WHEN count(*)=1 THEN min(v.stored_at_utc) END
                   FROM strategy_versions v WHERE v.account_id=a.id AND v.binding_id=coalesce(?,a.binding_id))
           FROM accounts a WHERE a.id=? AND a.mode='strategy'""", (binding_id, aid)
    ).fetchone()
    if not account:
        return set(), None
    cursor, config, attached = account
    try:
        market = normalize(strip_local_prefix(evidence_json(config)["codes"][0]))[1]
        through = datetime.fromisoformat(cursor)
        bound = close_date_bound(market, through)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
        return set(), ""
    try:
        expected = set()
        _add_sessions(expected, market, attached, through, limit)
        return expected, bound.isoformat()
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
        # Missing attachment evidence cannot extend the account's settlement clock.
        return set(), bound.isoformat()


def first_strategy_session(market: str, as_of: datetime):
    """Find the first session whose commitment is still open at attachment.

    Args:
        market: Strategy exchange calendar.
        as_of: Time the strategy was attached to the account.

    Returns:
        First eligible exchange session.
    """
    day = next_session(market, local_day(market, as_of))
    if as_of >= day.commitment:
        day = next_session(market, day.day + timedelta(days=1))
    return day


def prepare(
    prices: Prices, run_dir: str | Path, as_of: datetime, *, deadline=None, metadata=lookup, report_sha256=None
) -> Binding:
    """Test the actual run before creating or changing an account.

    Args:
        prices: Trusted raw market reader.
        run_dir: Completed daily run directory.
        as_of: Current cutoff.
        deadline: Optional monotonic deadline.
        metadata: Instrument resolver.
        report_sha256: Optional original report digest to verify before trial.

    Returns:
        Verified source, execution metadata and a trial decision.
    """
    strategy, report_sha256 = _load_run_with_report(run_dir, report_sha256=report_sha256)
    from .prices import instrument_from_row

    def resolve(symbol):
        row = prices.ledger.connection.execute("SELECT * FROM symbols WHERE symbol=?", (symbol,)).fetchone()
        return instrument_from_row(row) if row else metadata(*normalize(symbol), deadline)

    instruments = tuple(resolve(symbol) for symbol in strategy.symbols.values())
    market = instruments[0].market
    day = first_strategy_session(market, as_of)
    symbols = {item.symbol: item.market for item in instruments}
    data = prices.read(
        symbols,
        _begin(strategy.config, day.day, market),
        day.day - timedelta(days=1),
        as_of,
        deadline=deadline,
    )
    # An intraday attachment is a trial only. The next real decision still
    # requires today's close once that session is complete.
    cutoff = min(day.day, last_completed_day(market, as_of) + timedelta(days=1))
    require_actions(prices.ledger.connection, strategy.config, cutoff - timedelta(days=1))
    history = _history(prices.ledger.connection, data, symbols, cutoff)
    targets, level = evaluate_strategy(strategy, history, cutoff, _timeout(deadline), deadline=deadline)
    if strategy.source == SOURCE:
        targets = _personal(strategy, history, day.day)
    if "order_symbols" in strategy.config:
        targets = []  # Trial only. The actual ledger is available after creation.
    return Binding(strategy, str(run_dir), instruments, level, day.day, targets, report_sha256)


def decisions(ledger, account, binding, prices, as_of, timeline, deadline):
    """Calculate missing targets outside the write lock with per-day input cutoffs.

    Args:
        ledger: Account store.
        account: Account snapshot for optimistic validation.
        binding: Verified strategy inputs for this snapshot.
        prices: Raw price reader.
        as_of: Knowledge cutoff.
        timeline: Upcoming paper events.
        deadline: Absolute monotonic budget or None.

    Returns:
        A mapping of execution days to stored or newly computed decisions.
    """
    db = ledger.connection
    key = account["id"], account["binding_id"]
    strategy = binding.strategy
    symbols = {symbol: normalize(symbol)[1] for symbol in strategy.symbols.values()}
    market = next(iter(symbols.values()))
    days = [
        s.day
        for _, _, phase, s in timeline
        if phase == "open" and timestamp(s.commitment) > binding.stored_at
    ]
    completed = last_completed_day(market, as_of)
    following = next_session(market, completed + timedelta(days=1))
    if (
        timestamp(following.commitment) > binding.stored_at
        and following.day not in days
        and (not days or (following.day - days[-1]).days <= 14)
    ):
        days.append(following.day)
    if account["strategy_interface"] == "orders":
        days = days[:1]
    if days:
        # Validate even cached decisions, before persisting any new target.
        require_actions(db, strategy.config, min(completed, days[-1]))
    result = {}
    data = None
    for day in days:
        row = db.execute(
            """SELECT * FROM strategy_targets WHERE account_id=? AND binding_id=?
                            AND session_date=?""",
            (*key, day.isoformat()),
        ).fetchone()
        if row is None:
            if data is None:
                data = prices.read(
                    symbols,
                    _begin(strategy.config, day, market),
                    days[-1] - timedelta(days=1),
                    as_of,
                    deadline=deadline,
                )
            history = _history(db, data, symbols, day)
            if strategy.source == SOURCE:
                targets, level = _personal(strategy, history, day), "builtin"
            else:
                state = None
                if account["strategy_interface"] == "orders":
                    names = {v: k for k, v in strategy.symbols.items()}
                    state = {
                        "cash": float(ledger.cash(account["id"], account["base_currency"])),
                        "positions": [
                            {"symbol": names[p["symbol"]], "qty": p["qty"], "avg_cost": float(p["avg_cost"])}
                            for p in db.execute(
                                "SELECT * FROM positions WHERE account_id=?", (account["id"],)
                            )
                        ],
                    }
                targets, level = evaluate_strategy(
                    strategy, history, day, _timeout(deadline), state=state, deadline=deadline
                )
            with ledger.transaction():
                if ledger.account(account["id"])["ledger_seq"] != account["ledger_seq"]:
                    return {}
                _store(db, account, strategy.digest, day, targets, level, as_of)
                row = db.execute(
                    """SELECT * FROM strategy_targets WHERE account_id=? AND binding_id=?
                                    AND session_date=?""",
                    (*key, day.isoformat()),
                ).fetchone()
        if row["version_sha256"] != strategy.digest:
            raise ValueError("strategy_digest_mismatch")
        checked_decision(row["targets"], account["strategy_interface"], symbols=symbols)
        result[day] = row
    return result
