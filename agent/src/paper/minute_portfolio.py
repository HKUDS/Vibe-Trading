"""Asynchronous US/HK minute execution with immutable Paper continuations."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

from pydantic import Field, PlainSerializer, model_validator

from . import corporate
from .calendar import HK_SETTLEMENT_VERSION, US_SETTLEMENT_VERSION, _exchange, sale_release, session
from .fees import decimal, money
from .ledger import Ledger, encode, timestamp
from .matching.execution import cash_after_fill
from .execution_fees import _Input, _Rate, _Terms, _Weight
from .fill import HK_ETP_BANDS, HK_STOCK_TABLE
from .minute_basket import _instant, _paper_fill, _plan, _MINUTE, _hk_bands
from .reconciliation import BasketReference, reconcile
from .tape import _TS

_Code = Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9.-]{0,19}$")]
_Date = Annotated[date, PlainSerializer(str)]
_CENT = Decimal(".01")
_UNITS = {"hk": "HKD", "us": "USD"}


class _Security(_Input):
    market: Literal["hk", "us"]
    lot: int = Field(strict=True, ge=1, le=1000000)
    tick: _Rate = Field(gt=0)
    is_etf: bool = Field(default=False, strict=True)


class _Action(_Input):
    symbol: _Code
    ex_date: _Date
    pay_date: _Date | None = None
    cash: _Rate = Decimal(0)
    ratio: _Rate = Field(default=Decimal(1), gt=0)
    fractional_close: _Rate | None = Field(default=None, gt=0)


class _Previous(_Input):
    job_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    report_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class _Bar(_Input):
    at: _TS
    open: dict[_Code, Annotated[float, Field(strict=True, gt=0, lt=10**9)]]
    volume: dict[_Code, Annotated[int, Field(strict=True, ge=0, le=10**10)]]
    hkd_per_usd: _Rate | None = Field(default=None, gt=0)
    weights: dict[_Code, _Weight] | None = None
    decided_at: _TS | None = None


def _clock(start, end, markets):
    """Yield the union of confirmed sessions without assuming a fixed UTC offset."""
    day = _instant(start).date()
    while day <= _instant(end).date():
        for market in ("hk", "us"):
            if market not in markets:
                continue
            current = session(market, day)
            if not current:
                continue
            if not current.scheduled:
                raise ValueError("Outside confirmed exchange calendar")
            clock = _exchange(market)
            begin = int(current.opens.timestamp()) * 10**9
            stop = int(current.closes.timestamp()) * 10**9
            pause = clock.session_break_start(day.isoformat())
            if pause is not None and pause == pause:
                lunch = int(pause.timestamp()) * 10**9
                resume = int(clock.session_break_end(day.isoformat()).timestamp()) * 10**9
            else:
                lunch = resume = stop
            for left, right in ((begin, lunch), (resume, stop)):
                for at in range(left, right, _MINUTE):
                    if start <= at <= end:
                        yield at, market, current
        day += timedelta(days=1)


class MinutePortfolio(_Input):
    """USD funding with exchange-local bar opens and contemporaneous USD/HKD quotes."""

    kind: Literal["minute_portfolio"]
    instruments: dict[_Code, _Security] = Field(min_length=2, max_length=100)
    initial_cash: Annotated[Decimal, Field(gt=0, le=10**12, decimal_places=2), PlainSerializer(str)]
    fee_periods: list[_Terms] = Field(min_length=1, max_length=100)
    participation: float = Field(gt=0, le=1)
    slippage_bps: float = Field(ge=0, lt=10000)
    impact: float = Field(ge=0, le=1)
    fx_spread_bps: _Rate = Field(lt=10000)
    settlement_sessions: (
        dict[Literal["us", "hk"], dict[str, Annotated[int, Field(strict=True, ge=0, le=10)]]] | None
    ) = None
    actions: list[_Action] = Field(default_factory=list, max_length=10000)
    bars: list[_Bar] = Field(min_length=1, max_length=50000)
    previous: _Previous | None = None
    broker: BasketReference | None = None

    @model_validator(mode="after")
    def _validate(self):
        symbols = defaultdict(set)
        for s, sec in self.instruments.items():
            symbols[sec.market].add(s)
            if sec.market == "us" and (sec.lot != 1 or sec.tick != _CENT):
                raise ValueError("US execution requires unit lots and cent ticks")
        if sum(len(b.open) for b in self.bars) > 200000:
            raise ValueError("Split the tape at 200000 symbol minutes")
        if self.settlement_sessions is not None:
            if self.settlement_sessions.keys() != symbols.keys():
                raise ValueError("Cover each active market in settlement_sessions")
            for schedule in self.settlement_sessions.values():
                if not schedule or any(str(date.fromisoformat(d)) != d for d in schedule):
                    raise ValueError("Use ISO effective dates for settlement")
        days = [x.effective for x in self.fee_periods]
        if days != sorted(set(days)) or days[0] > _instant(self.bars[0].at).date():
            raise ValueError("Fee periods must cover the tape in date order")
        seen = set()
        for a in self.actions:
            key = a.symbol, a.ex_date
            if a.symbol not in self.instruments or key in seen or (not a.cash and a.ratio == 1):
                raise ValueError("Supply one nonempty action per symbol and ex-date")
            seen.add(key)
            if a.pay_date and (not a.cash or a.pay_date < a.ex_date):
                raise ValueError("Invalid dividend payment date")
            current = session(self.instruments[a.symbol].market, a.ex_date)
            if not current or not self.bars[0].at <= int(current.opens.timestamp()) * 10**9 <= self.bars[-1].at:
                raise ValueError("Include actions only at a covered exchange opening")
            if a.fractional_close and self.bars[-1].at + _MINUTE < int(current.closes.timestamp()) * 10**9:
                raise ValueError("Include the local close for fractional settlement")
        first, last = self.bars[0].at, self.bars[-1].at
        if last - first > 366 * 1440 * _MINUTE:
            raise ValueError("Split long histories into continuations")
        for b, (at, m, _) in zip(self.bars, _clock(first, last, symbols), strict=True):
            if "hk" in symbols and b.hkd_per_usd is None:
                raise ValueError("HK holdings require hkd_per_usd on every minute, including US hours")
            if b.at != at or b.open.keys() != symbols[m] or b.volume.keys() != symbols[m]:
                raise ValueError("Missing, duplicate or off-session symbol minute")
            if (b.weights is None) != (b.decided_at is None):
                raise ValueError("Supply a decision time with every target")
            if b.weights is not None and (b.weights.keys() != symbols[m] or sum(b.weights.values()) > 1):
                raise ValueError("Supply all active symbols and unlevered weights")
        return self


def _holding(db, aid, symbols):
    held = dict.fromkeys(symbols, 0)
    held.update(db.execute("SELECT symbol,qty FROM positions WHERE account_id=?", (aid,)))
    return held


def _due(db, aid):
    return [
        dict(row)
        for row in db.execute(
            "SELECT symbol,market,currency,ex_date,amount,pay_date FROM dividend_receivables WHERE account_id=? ORDER BY symbol,ex_date",
            (aid,),
        )
    ]


def _actions(req, ledger):
    db = ledger.connection
    for a in req.actions:
        db.execute(
            "INSERT INTO corporate_events VALUES(?,?,?,?,?,?)",
            (
                a.symbol,
                str(a.ex_date),
                str(a.ratio),
                str(a.cash),
                "minute_portfolio",
                timestamp(_instant(req.bars[0].at)),
            ),
        )
        if a.pay_date:
            db.execute("INSERT INTO dividend_dates VALUES(?,?,?)", (a.symbol, str(a.ex_date), str(a.pay_date)))


def _replay(req, previous, ledger=None):
    db = ledger.connection if ledger else None
    symbols = sorted(req.instruments)
    held = dict.fromkeys(symbols, 0)
    cash = {"USD": money(req.initial_cash), "HKD": money(Decimal(0))}
    marks, prior, due, volume, chain = {}, {}, [], 0, ""
    pending = {}
    month = None
    if previous:
        held = previous["positions"].copy()
        cash = {k: decimal(v) for k, v in previous["cash"].items()}
        marks = previous["marks"].copy()
        prior = {k: SimpleNamespace(at=v["at"], volume=v["volume"].copy()) for k, v in previous["prior"].items()}
        due = previous["receivables"].copy()
        pending = {(int(r["at"]), r["currency"]): decimal(r["amount"]) for r in previous.get("pending_sales", [])}
        volume, month, chain = previous["month_shares"], previous["month"], previous["state_sha256"]
    if ledger:
        if not previous:
            aid = ledger.create(
                "Minute portfolio", "USD", req.initial_cash, _instant(req.bars[0].at), request_id="portfolio"
            )
            db.executemany(
                "INSERT INTO symbols VALUES(?,?,?,NULL,?)",
                [(s, i.market, _UNITS[i.market], i.is_etf) for s, i in req.instruments.items()],
            )
        else:
            aid = db.execute("SELECT id FROM accounts").fetchone()[0]
            if (
                _holding(db, aid, symbols) != held
                or _due(db, aid) != due
                or any(ledger.cash(aid, u) != cash[u] for u in cash)
            ):
                raise ValueError("Paper account no longer agrees with its pinned state")
        account = ledger.account(aid)
        _actions(req, ledger)
    actions = defaultdict(dict)
    for act in req.actions:
        actions[req.instruments[act.symbol].market, act.ex_date][act.symbol] = act
    fills, orders, exchanges, events, sessions = [], [], [], [], {}
    spread = req.fx_spread_bps / 10000

    def convert(at, usd, hkd, rate):
        cash["USD"] += usd
        cash["HKD"] += hkd
        receipt = dict(at=str(at), usd=str(usd), hkd=str(hkd), rate=str(rate))
        exchanges.append(receipt)
        if ledger:
            for u, v in cash.items():
                ledger.set_cash(aid, u, v)
            ledger.event(aid, _instant(at), "fx", "minute_portfolio", receipt)

    def outstanding():
        return [dict(at=str(t), currency=u, amount=str(v)) for (t, u), v in sorted(pending.items())]

    fractions = {}
    for b, (at, m, current) in zip(
        req.bars, _clock(req.bars[0].at, req.bars[-1].at, {i.market for i in req.instruments.values()}), strict=True
    ):
        day = current.day
        unit = _UNITS[m]
        rate = b.hkd_per_usd
        if month != str(day)[:7]:
            volume, month = 0, str(day)[:7]
        if (at, unit) in pending:
            released = pending.pop((at, unit))
            cash[unit] += released
            if ledger:
                ledger.set_cash(aid, unit, cash[unit])
                ledger.event(aid, _instant(at), "settlement", "sale_paid", dict(currency=unit, amount=released))
        if _instant(at) == current.opens:
            today = actions[m, day]
            bars = {}
            for s, a in today.items():
                old = held[s]
                count = old * a.ratio
                if count != int(count):
                    if not a.fractional_close:
                        raise ValueError("Provide the fractional settlement close")
                    bars[s] = {day: SimpleNamespace(close=a.fractional_close)}
                    fractions[s] = count - int(count)
                if a.ratio != 1 and m in prior:
                    prior[m].volume[s] = int(prior[m].volume[s] * a.ratio)
                if old:
                    events.append(
                        dict(symbol=s, day=str(day), shares=old, ratio=str(a.ratio), dividend=str(money(old * a.cash)))
                    )
                    if not ledger:
                        held[s] = int(count)
                        if a.cash:
                            due.append(
                                dict(
                                    symbol=s,
                                    market=m,
                                    currency=unit,
                                    ex_date=str(day),
                                    amount=str(money(old * a.cash)),
                                    pay_date=str(a.pay_date) if a.pay_date else None,
                                )
                            )
            if ledger:
                corporate.apply(ledger, account, current, m, bars)
                cash[unit] = money(ledger.cash(aid, unit))
                held = _holding(db, aid, symbols)
                due = _due(db, aid)
            else:
                for r in due[:]:
                    if r["market"] == m and r["pay_date"] and r["pay_date"] <= str(day):
                        cash[unit] += decimal(r["amount"])
                        due.remove(r)
                due.sort(key=lambda r: (r["symbol"], r["ex_date"]))
        marks.update(b.open)

        def nav():
            balances = cash.copy()
            for s, n in held.items():
                if n or s in fractions:
                    balances[_UNITS[req.instruments[s].market]] += (n + fractions.get(s, 0)) * decimal(marks[s])
            for (_, u), v in pending.items():
                balances[u] += v
            for r in due:
                balances[r["currency"]] += decimal(r["amount"])
            if not balances["HKD"]:
                return money(balances["USD"])
            return money(balances["USD"] + balances["HKD"] / rate)

        if b.weights is not None:
            if m not in prior or not prior[m].at <= b.decided_at < at:
                raise ValueError("Target must follow the last local open and precede this fill")
            available = cash[unit]
            if m == "hk":
                available += (cash["USD"] * rate / (1 + spread)).quantize(_CENT, rounding=ROUND_DOWN)
            period = next(x for x in reversed(req.fee_periods) if x.effective <= day)
            lag = 0
            if req.settlement_sessions is not None:
                schedule = req.settlement_sessions[m]
                effective = max((d for d in schedule if d <= str(day)), default=None)
                if effective is None:
                    raise ValueError(f"Missing settlement schedule for {m} on {day}")
                lag = schedule[effective]
            planned, trades = _plan(
                req,
                b,
                prior[m],
                available,
                {s: held[s] for s in sorted(b.open)},
                volume,
                period,
                defer_sales=lag > 0,
                equity=nav() * (rate if m == "hk" else 1),
                instruments=req.instruments if m == "hk" else None,
            )
            orders.extend(planned)
            if m == "hk":
                running = peak = Decimal(0)
                for side, n, p, _, fee in trades.values():
                    delta = cash_after_fill(Decimal(0), side, n, p, fee.total)
                    running -= min(delta, 0) if lag else delta
                    peak = max(peak, running)
                need = max(Decimal(0), peak - cash["HKD"])
                if need:
                    usd = (need * (1 + spread) / rate).quantize(_CENT, rounding=ROUND_UP)
                    convert(at, -usd, need, rate)
            for s, trade in trades.items():
                side, n, p, _, fee = trade
                if ledger:
                    n, p, charge, parts = _paper_fill(ledger, account, b, s, trade)
                else:
                    cash[unit] = cash_after_fill(cash[unit], side, n, p, fee.total)
                    held[s] += n if side == "buy" else -n
                    charge, parts = str(fee.total), json.loads(encode(fee.breakdown))
                if lag and side == "sell":
                    proceeds = money(n * decimal(p) - decimal(charge))
                    if proceeds > 0:
                        release = sale_release(m, current, lag)
                        when = int(release.opens.timestamp()) * 10**9
                        pending[when, unit] = pending.get((when, unit), Decimal(0)) + proceeds
                        if ledger:
                            ledger.set_cash(aid, unit, ledger.cash(aid, unit) - proceeds)
                            ledger.event(
                                aid,
                                _instant(at),
                                "settlement",
                                "sale_due",
                                dict(symbol=s, currency=unit, amount=proceeds, at=str(when)),
                            )
                        else:
                            cash[unit] -= proceeds
                if m == "us":
                    volume += n
                fills.append(
                    dict(
                        symbol=s,
                        at=str(at),
                        quantity=n if side == "buy" else -n,
                        price=str(p),
                        fee=charge,
                        currency=unit,
                        components=parts,
                    )
                )
            if ledger:
                cash[unit] = money(ledger.cash(aid, unit))
                held = _holding(db, aid, symbols)
        if fractions and _instant(at) + timedelta(minutes=1) == current.closes:
            if ledger:
                corporate.pay_fractions(ledger, aid, current, m)
                cash[unit] = money(ledger.cash(aid, unit))
            else:
                for s, frac in fractions.items():
                    cash[unit] += money(frac * actions[m, day][s].fractional_close)
            fractions.clear()
        if cash["HKD"] < 0:
            raise ValueError("Negative HKD after local settlement")
        if cash["HKD"]:
            hkd = cash["HKD"]
            usd = (hkd * (1 - spread) / rate).quantize(_CENT, rounding=ROUND_DOWN)
            convert(at, usd, -hkd, rate)
        if min(cash.values()) < 0:
            raise ValueError("Negative available cash")
        equity = nav()
        state = dict(
            at=str(at),
            cash={k: str(v) for k, v in cash.items()},
            positions=held.copy(),
            equity=str(equity),
            receivables=due.copy(),
            month_shares=volume,
        )
        if req.settlement_sessions is not None:
            state["pending_sales"] = outstanding()
        chain = sha256((chain + encode(state)).encode()).hexdigest()
        sessions[f"{day}-{m}"] = state
        prior[m] = SimpleNamespace(at=at, volume=b.volume.copy())
    if ledger:
        if (
            _holding(db, aid, symbols) != held
            or _due(db, aid) != due
            or any(ledger.cash(aid, u) != cash[u] for u in cash)
        ):
            raise ValueError("Paper ledger diverged during settlement")
        ledger.bump(aid)
        db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?", (timestamp(_instant(at)), aid))
    return dict(
        **state,
        month=month,
        marks=marks,
        prior={m: vars(v) for m, v in prior.items()},
        balance=str(cash["USD"]),
        state_sha256=chain,
        minutes=len(req.bars),
        sessions=sessions,
        orders=orders,
        fills=fills,
        conversions=exchanges,
        actions=events,
    )


def compare_portfolio(request: MinutePortfolio, root: Path, parent=None):
    """Replay one immutable continuation, checking both ledger state and submitted policy.

    Args:
        request: Validated minute inputs.
        root: Fresh research study directory.
        parent: Verified previous study directory and report.

    Returns:
        Batch and Paper journals plus an immutable database digest.

    Raises:
        ValueError: State, continuation, session or account checks failed.
    """
    policy = request.model_dump(exclude={"previous", "actions", "bars", "broker"})
    if any((request.settlement_sessions or {}).get("us", {}).values()):
        policy["settlement_calendar"] = US_SETTLEMENT_VERSION
    if any((request.settlement_sessions or {}).get("hk", {}).values()):
        policy["hk_settlement_calendar"] = HK_SETTLEMENT_VERSION
    for sec in request.instruments.values():
        if _hk_bands(sec, _instant(request.bars[0].at).date()):
            if sec.is_etf:
                policy["hk_etp_bands"] = [[upper, str(step)] for upper, step in HK_ETP_BANDS]
            else:
                # Pin the schedule across windows, including future effective dates.
                policy["hk_stock_bands"] = HK_STOCK_TABLE["bands"]
                policy["hk_stock_changes"] = {d.isoformat(): v for d, v in HK_STOCK_TABLE["changes"].items()}
    config = sha256(encode(policy).encode()).hexdigest()
    path = root / "minute.sqlite"
    if any(
        p.exists() or p.is_symlink()
        for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm"), Path(str(path) + "-journal"))
    ):
        raise ValueError("Use a fresh study for a new continuation")
    previous = None
    if bool(parent) != bool(request.previous):
        raise ValueError("Missing previous report")
    if parent:
        base, report = parent
        if report.get("policy_sha256") != config or report["batch"] != report["incremental"]:
            raise ValueError("Changed account policy or divergent prior journals")
        previous = report["batch"]
        start = int(previous["at"]) + _MINUTE
        first = request.bars[0].at
        if (
            first < start
            or first - start > 366 * 1440 * _MINUTE
            or next(_clock(start, first, {s.market for s in request.instruments.values()}))[0] != first
        ):
            raise ValueError("Missing or overlapping continuation")
        source = base / "minute.sqlite"
        if source.is_symlink() or not source.is_file():
            raise ValueError("Missing original Paper ledger")
        data = source.read_bytes()
        if sha256(data).hexdigest() != report["ledger_sha256"]:
            raise ValueError("Paper ledger digest mismatch")
        with path.open("xb") as f:
            f.write(data)
    batch = _replay(request, previous)
    with Ledger.open(path) as ledger, ledger.transaction():
        incremental = _replay(request, previous, ledger)
    differences = [k for k in batch if batch[k] != incremental[k]]
    check = reconcile(request, batch) if request.broker else None
    result = dict(
        kind="execution",
        feed="bar_open",
        engine="paper",
        version="minute_portfolio_v1",
        currency="USD",
        batch=batch,
        incremental=incremental,
        differences=differences,
        identical=not differences and (not check or check["status"] == "matched"),
        policy_sha256=config,
        ledger_sha256=sha256(path.read_bytes()).hexdigest(),
    )
    if check:
        result.update(simulation_identical=not differences, broker_check=check)
        differences.extend("broker." + k for k in check["differences"])
    return result
