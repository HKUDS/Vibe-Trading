"""Replay synchronized US minute opens against one cash account and a fresh Paper ledger."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from bisect import bisect_right
import json
from typing import Annotated, Literal

from pydantic import Field, PlainSerializer, model_validator

from backtest.engines.base import target_exposure
from .booking import book
from .calendar import next_session, session
from .execution_fees import _Input, _Terms, _Weight
from .fees import calculate, decimal, money
from .fill import HK_ETP_BANDS, _hk_stock_bands
from .ledger import Ledger, encode, timestamp
from .matching.execution import cash_after_fill
from .matching.volume_policy import market_cap
from .reconciliation import BasketReference, reconcile
from .tape import _TS
from src.quantlib.impact import _execution_tick

_Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9-]{0,15}$")]
_MINUTE = 60_000_000_000


def _hk_bands(instrument, day):
    # The table minimum selects exchange increments. Other ticks stay fixed.
    if instrument.market != "hk":
        return ()
    bands = HK_ETP_BANDS if instrument.is_etf else _hk_stock_bands(day)
    return bands if instrument.tick == bands[0][1] else ()


class _Minute(_Input):
    at: _TS
    open: dict[_Symbol, Annotated[float, Field(gt=0, lt=10**9)]]
    volume: dict[_Symbol, Annotated[int, Field(strict=True, ge=0, le=10**10)]]
    weights: dict[_Symbol, _Weight] | None = None
    decided_at: _TS | None = None


def _instant(ns):
    return datetime.fromtimestamp(ns // 10**9, UTC) + timedelta(microseconds=ns % 10**9 // 1000)


class MinuteBasket(_Input):
    """One synchronized USD equity universe, with decisions committed before the open."""

    kind: Literal["minute_basket"]
    initial_cash: Annotated[Decimal, Field(gt=0, le=10**12, decimal_places=2), PlainSerializer(str)]
    participation: float = Field(gt=0, le=1)
    slippage_bps: float = Field(ge=0, lt=10000)
    impact: float = Field(ge=0, le=1)
    fee_periods: list[_Terms] = Field(min_length=1, max_length=100)
    month_to_date_shares: int = Field(default=0, ge=0, le=10**12, strict=True)
    bars: list[_Minute] = Field(min_length=2, max_length=50000)
    broker: BasketReference | None = None

    @model_validator(mode="after")
    def _continuous(self):
        first = self.bars[0]
        symbols = first.open.keys()
        if not 2 <= len(symbols) <= 100 or len(symbols) * len(self.bars) > 200000:
            raise ValueError("Use 2 to 100 symbols and at most 200000 symbol minutes")
        days = [p.effective for p in self.fee_periods]
        if days != sorted(set(days)) or days[0] > _instant(first.at).date():
            raise ValueError("Supply ordered fee periods covering the start of the tape")
        current = None
        previous = None
        expected = None
        for bar in self.bars:
            if bar.open.keys() != symbols or bar.volume.keys() != symbols:
                raise ValueError("Every minute must contain the complete basket")
            instant = _instant(bar.at)
            if current is None:
                current = session("us", instant.date())
            if not current or not current.scheduled or not current.opens <= instant < current.closes:
                raise ValueError("Outside a confirmed US trading session")
            if bar.at % _MINUTE or (expected is not None and instant != expected):
                raise ValueError("Missing or unordered US trading minute")
            if bar.weights is not None:
                if not previous or not bar.decided_at or not previous.at <= bar.decided_at < bar.at:
                    raise ValueError("Commit weights after the previous open and before execution")
                if bar.weights.keys() != symbols or sum(bar.weights.values()) > 1:
                    raise ValueError("Supply complete unlevered basket weights")
            elif bar.decided_at is not None:
                raise ValueError("A decision requires weights")
            previous = bar
            expected = instant + timedelta(minutes=1)
            if expected == current.closes and bar is not self.bars[-1]:
                current = next_session("us", current.day + timedelta(days=1))
                expected = current.opens
        return self


def _affordable(buys, volume, tiers, priced):
    """Search largest scales first. Cost is monotone only within a fixed set of tiers."""
    thresholds = [tier.after for tier in tiers]
    # Any two different lot breakpoints i/a and j/b differ by >= 1/(a*b).
    # An integer grid finer than that visits every attainable rounded basket.
    scale = max(buys.values()) ** 2 + 1

    def candidate(step):
        done = volume
        basket, bands = {}, []
        for symbol, target in buys.items():
            bands.append(bisect_right(thresholds, done))
            basket[symbol] = target * step // scale
            done += basket[symbol]
        return basket, bands

    def search(lo, hi):
        upper, high_bands = candidate(hi)
        balance, plan = priced(upper)
        if balance >= 0:
            return plan
        lower, low_bands = candidate(lo)
        if lower == upper or (low_bands == high_bands and priced(lower)[0] < 0):
            return None
        mid = (lo + hi) // 2
        larger = search(mid + 1, hi)
        return larger if larger is not None else search(lo, mid)

    return search(0, scale)


def _plan(req, bar, prior, cash, held, volume, period, *, equity=None, instruments=None, defer_sales=False):
    """Size simultaneously, sell first and fit the buys to actual available proceeds."""
    day = _instant(bar.at).date()
    if equity is None:
        equity = cash + sum(held[s] * decimal(bar.open[s]) for s in sorted(held))
    hk = instruments is not None
    orders, buys, fills = {}, {}, {}

    def quote(s, delta, done):
        size = abs(delta)
        direction = 1 if delta > 0 else -1
        side = "buy" if delta > 0 else "sell"
        price = _execution_tick(
            bar.open[s],
            direction,
            req.slippage_bps,
            size,
            prior.volume[s],
            req.impact,
            instruments[s].tick if hk else Decimal("0.01"),
            bands=_hk_bands(instruments[s], day) if hk else (),
        )
        if price <= 0:
            raise ValueError("Impact implies a nonpositive execution price")
        params = {"schedule": "engine", "overrides": {}, "hk_exchange": True} if hk else period._params(done)
        fee = calculate(params, "hk" if hk else "us", day, side, size, price, is_etf=hk and instruments[s].is_etf)
        return (side, size, price, params, fee)

    for s in sorted(held):
        lot = instruments[s].lot if hk else 1
        desired = int(target_exposure(bar.weights[s], equity, 1) / decimal(bar.open[s])) // lot * lot
        if desired > 10**10:
            raise ValueError("Minute target exceeds supported share count")
        delta = desired - held[s]
        if not delta:
            continue
        cap = market_cap(prior.volume[s], req.participation, lot)
        size = min(abs(delta), cap)
        orders[s] = dict(symbol=s, at=str(bar.at), requested=delta, submitted=0, filled=0)
        if delta % lot:
            orders[s]["rejected"] = "odd_lot"
        elif not size:
            orders[s]["rejected"] = "volume_cap"
        elif delta < 0:
            sale = quote(s, -size, volume)
            after = cash_after_fill(cash, "sell", size, sale[2], sale[4].total)
            if after < 0:
                orders[s]["rejected"] = "insufficient_cash"
                continue
            fills[s] = sale
            cash = min(cash, after) if defer_sales else after
            volume += size
        else:
            buys[s] = size // lot

    def priced(basket):
        balance, done, plan = cash, volume, {}
        for s, size in basket.items():
            if size:
                size *= instruments[s].lot if hk else 1
                trade = quote(s, size, done)
                balance = cash_after_fill(balance, "buy", size, trade[2], trade[4].total)
                plan[s] = trade
                done += size
        return balance, plan

    remaining, purchases = priced(buys)
    if remaining < 0:
        purchases = _affordable(buys, volume, () if hk else period.tiers, priced)
        if purchases is None:
            raise ValueError("Basket exceeds available cash")
        for s in buys.keys() - purchases.keys():
            orders[s]["rejected"] = "insufficient_cash"
    fills.update(purchases)
    for s, trade in fills.items():
        orders[s].update(submitted=trade[1], filled=trade[1])
    return list(orders.values()), fills


def _paper_fill(ledger, account, bar, symbol, trade):
    side, size, price, params, _ = trade
    instant = _instant(bar.at)
    key = f"{bar.at}-{symbol}"
    db = ledger.connection
    db.execute(
        """INSERT INTO orders(fee_params,id,account_id,client_order_id,request_hash,symbol,side,qty,
            type,submitted_at,next_fill_instant,session_date,phase,commitment_utc,status,source)
            VALUES (?,?,?,?,?,?,?,?,'market',?,?,?,'open',?,'open','strategy')""",
        (
            encode(params),
            key,
            account["id"],
            key,
            encode([symbol, side, size]),
            symbol,
            side,
            size,
            timestamp(_instant(bar.decided_at)),
            timestamp(instant),
            str(instant.date()),
            timestamp(instant),
        ),
    )
    row = db.execute(
        "SELECT o.*,s.market,s.currency,s.is_etf FROM orders o JOIN symbols s USING(symbol) WHERE o.id=?", (key,)
    ).fetchone()
    if not book(ledger, account, row, instant.date(), instant, price, "minute_basket"):
        raise ValueError(f"Paper rejected the fitted order for {symbol} at {bar.at}")
    saved = db.execute("SELECT price,qty,fee,fee_breakdown FROM fills WHERE order_id=?", (key,)).fetchone()
    return saved["qty"], saved["price"], saved["fee"], json.loads(saved["fee_breakdown"])


def _replay(req, ledger=None):
    symbols = sorted(req.bars[0].open)
    cash = money(req.initial_cash)
    held = dict.fromkeys(symbols, 0)
    if ledger:
        aid = ledger.create("Minute replay", "USD", cash, _instant(req.bars[0].at), request_id="replay")
        account = ledger.account(aid)
        with ledger.transaction() as db:
            db.executemany("INSERT INTO symbols VALUES(?,'us','USD',NULL,0)", [(s,) for s in symbols])
    month, volume, period = None, req.month_to_date_shares, 0
    fills, orders, sessions = [], [], {}
    digest = sha256()
    prior = None
    for bar in req.bars:
        day = _instant(bar.at).date()
        if month and month != (day.year, day.month):
            volume = 0
        month = day.year, day.month
        if bar.weights is not None:
            while period + 1 < len(req.fee_periods) and req.fee_periods[period + 1].effective <= day:
                period += 1
            planned, trades = _plan(req, bar, prior, cash, held, volume, req.fee_periods[period])
            orders.extend(planned)
            for symbol, trade in trades.items():
                side, size, price, _, fee = trade
                if ledger:
                    size, price, charge, components = _paper_fill(ledger, account, bar, symbol, trade)
                else:
                    cash = cash_after_fill(cash, side, size, price, fee.total)
                    held[symbol] += size if side == "buy" else -size
                    charge, components = str(fee.total), json.loads(encode(fee.breakdown))
                fills.append(
                    dict(
                        symbol=symbol,
                        at=str(bar.at),
                        quantity=size if side == "buy" else -size,
                        price=str(price),
                        fee=charge,
                        components=components,
                    )
                )
                volume += size
            if ledger:
                cash = ledger.cash(aid, "USD")
                held = dict.fromkeys(symbols, 0)
                held.update(db.execute("SELECT symbol,qty FROM positions WHERE account_id=?", (aid,)))
        equity = money(cash + sum(held[s] * decimal(bar.open[s]) for s in symbols))
        state = dict(at=str(bar.at), cash=str(cash), positions=held.copy(), equity=str(equity), month_shares=volume)
        digest.update(encode(state).encode())
        sessions[str(day)] = state
        prior = bar
    return dict(
        balance=str(cash),
        positions=held,
        equity=str(equity),
        orders=orders,
        fills=fills,
        sessions=sessions,
        minutes=len(req.bars),
        state_sha256=digest.hexdigest(),
    )


def compare_basket(request: MinuteBasket) -> dict:
    """Compare independent balances, holdings, execution journals and minute state hashes.

    Args:
        request: Complete USD minute tape with causal, unlevered weights.

    Returns:
        The batch simulation, incremental Paper journal and optional broker check.
    """
    tape = request.model_copy(update={"broker": None})
    batch = _replay(tape)
    with Ledger.open(":memory:") as ledger, ledger.transaction():
        incremental = _replay(tape, ledger)
    differences = [k for k in batch if batch[k] != incremental[k]]
    check = reconcile(request, batch) if request.broker else None
    result = dict(
        kind="execution",
        feed="bar_open",
        engine="paper",
        version="minute_basket_v1",
        currency="USD",
        identical=not differences and (not check or check["status"] == "matched"),
        batch=batch,
        incremental=incremental,
        differences=differences,
    )
    if check:
        result.update(simulation_identical=not differences, broker_check=check)
        differences.extend("broker." + k for k in check["differences"])
    return result
