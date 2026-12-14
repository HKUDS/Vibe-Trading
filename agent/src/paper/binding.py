"""Bind a verified daily run and persist each session's decision before execution."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

from .personal import SOURCE, observations
from .calendar import local_day, next_session, session
from .fees import decimal, schedule_defaults, snapshot
from .ledger import Ledger, encode, timestamp
from .prices import Instrument, Prices, last_completed_day, lookup, normalize
from .strategy import Strategy, evaluate_strategy, load_run


@dataclass(frozen=True)
class Binding:
    """Prepared strategy inputs for an atomic account setup."""

    strategy: Strategy
    run: str
    instruments: tuple[Instrument, ...]
    level: str
    first_day: date
    targets: dict

    @property
    def identity(self):
        """Identify a creation request independently of its processing time."""
        return [self.run, self.strategy.digest]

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
            if (existing["market"], existing["currency"]) != (item.market, item.currency):
                raise ValueError("instrument_identity_changed")
        market = self.instruments[0].market
        overrides = json.loads(account["fee_overrides"])
        config = self.strategy.config
        overrides[market] = {
            k: str(decimal(config[k]))
            for k, value in schedule_defaults("engine", market).items()
            if k in config and decimal(config[k]) != decimal(value)
        }
        snapshot(account["fee_schedule"], market, overrides[market])
        lots = json.loads(account["hk_lot_sizes"])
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
                "orders"
                if "order_symbols" in config
                else "personal"
                if self.strategy.source == SOURCE
                else "generate",
                self.strategy.config_json,
                self.level,
                account_id,
            ),
        )
        db.execute(
            "INSERT INTO strategy_versions VALUES (?,?,?,?,?,?)",
            (account_id, key, self.strategy.digest, self.strategy.source, stamp, stamp),
        )
        ledger.event(
            account_id,
            as_of,
            "strategy",
            "attach",
            {
                "version": self.strategy.digest,
                "binding_id": key,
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
    personal = account["strategy_interface"] == "personal"
    market = normalize(json.loads(account["strategy_config"])["codes"][0].removeprefix("local:"))[1]
    field = (
        "orders" if account["strategy_interface"] == "orders" else "observation" if personal else "weights"
    )
    payload = {"isolation": level, field: targets}
    params = snapshot(account["fee_schedule"], market, json.loads(account["fee_overrides"]).get(market, {}))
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
    warmup = config.get("warmup_bars") or 250
    if config.get("evaluation_start_date"):
        warmup = max(
            warmup,
            (
                date.fromisoformat(config["evaluation_start_date"]) - date.fromisoformat(config["start_date"])
            ).days,
        )
    cursor = day
    while warmup > 0 and cursor > date(2005, 1, 4):
        cursor -= timedelta(days=1)
        if session(market, cursor):
            warmup -= 1
    return min(cursor, date.fromisoformat(config["start_date"])) if "start_date" in config else cursor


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


def prepare(
    prices: Prices, run_dir: str | Path, as_of: datetime, *, deadline=None, metadata=lookup
) -> Binding:
    """Test the actual run before creating or changing an account.

    Args:
        prices: Trusted raw market reader.
        run_dir: Completed daily run directory.
        as_of: Current cutoff.
        deadline: Optional monotonic deadline.
        metadata: Instrument resolver.

    Returns:
        Verified source, execution metadata and a trial decision.
    """
    strategy = load_run(run_dir)
    from .prices import instrument_from_row

    def resolve(symbol):
        row = prices.ledger.connection.execute("SELECT * FROM symbols WHERE symbol=?", (symbol,)).fetchone()
        return instrument_from_row(row) if row else metadata(*normalize(symbol), deadline)

    instruments = tuple(resolve(symbol) for symbol in strategy.symbols.values())
    market = instruments[0].market
    day = next_session(market, local_day(market, as_of))
    if as_of >= day.commitment:
        day = next_session(market, day.day + timedelta(days=1))
    symbols = {item.symbol: item.market for item in instruments}
    data = prices.read(
        symbols,
        _begin(strategy.config, day.day, market),
        day.day - timedelta(days=1),
        as_of,
        deadline=deadline,
    )
    history = _history(prices.ledger.connection, data, symbols, day.day)
    targets, level = evaluate_strategy(strategy, history, day.day, _timeout(deadline))
    if strategy.source == SOURCE:
        targets = _personal(strategy, history, day.day)
    if "order_symbols" in strategy.config:
        targets = []  # Trial only. The actual ledger is available after creation.
    return Binding(strategy, str(run_dir), instruments, level, day.day, targets)


def decisions(ledger, account, prices, as_of, timeline, deadline):
    """Calculate missing targets outside the write lock with per-day input cutoffs.

    Args:
        ledger: Account store.
        account: Account snapshot for optimistic validation.
        prices: Raw price reader.
        as_of: Knowledge cutoff.
        timeline: Upcoming paper events.
        deadline: Absolute monotonic budget or None.

    Returns:
        A mapping of execution days to stored or newly computed decisions.
    """
    db = ledger.connection
    key = account["id"], account["binding_id"]
    version = db.execute(
        "SELECT * FROM strategy_versions WHERE account_id=? AND binding_id=?", key
    ).fetchone()
    strategy = Strategy(version["source"], account["strategy_config"])
    if strategy.digest != version["sha256"]:
        raise ValueError("strategy_digest_mismatch")
    symbols = {symbol: normalize(symbol)[1] for symbol in strategy.symbols.values()}
    market = next(iter(symbols.values()))
    days = [
        s.day
        for _, _, phase, s in timeline
        if phase == "open" and timestamp(s.commitment) > version["stored_at_utc"]
    ]
    following = next_session(market, last_completed_day(market, as_of) + timedelta(days=1))
    if (
        timestamp(following.commitment) > version["stored_at_utc"]
        and following.day not in days
        and (not days or (following.day - days[-1]).days <= 14)
    ):
        days.append(following.day)
    if account["strategy_interface"] == "orders":
        days = days[:1]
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
                targets, level = evaluate_strategy(strategy, history, day, _timeout(deadline), state=state)
            with ledger.transaction():
                if ledger.account(account["id"])["ledger_seq"] != account["ledger_seq"]:
                    return {}
                _store(db, account, strategy.digest, day, targets, level, as_of)
                row = db.execute(
                    """SELECT * FROM strategy_targets WHERE account_id=? AND binding_id=?
                                    AND session_date=?""",
                    (*key, day.isoformat()),
                ).fetchone()
        result[day] = row
    return result
