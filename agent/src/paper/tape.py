"""Offline target replay through NautilusTrader's simulated exchange."""

from collections import deque
from hashlib import sha256
from heapq import merge
import json
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, PrivateAttr, model_validator

from src.paper.reconciliation import BrokerReference, reconcile
from src.paper.fees import decimal, money
from src.paper.execution_fees import OrderFees, _TapeTerms, _trading_day
from src.paper.matching.volume_policy import market_cap
from src.quantlib.option_margin import Exposure, PortfolioMargin, stress_margin
from src.quantlib.impact import _execution_tick

_TS = Annotated[
    int,
    Field(strict=True, gt=0, lt=2**63),
    BeforeValidator(lambda x: int(x) if isinstance(x, str) and x.isdecimal() else x),
    PlainSerializer(str, return_type=str),
]
_Price = Annotated[float, Field(gt=0, lt=1e9)]
_Size = Annotated[int, Field(strict=True, gt=0, le=10**10)]


class _Route(BaseModel):
    """One observed venue and a deterministic order transit time."""

    model_config = ConfigDict(extra="forbid")
    venue: str = Field(pattern=r"^[A-Z0-9_-]{1,24}$")
    latency_ns: int = Field(strict=True, ge=0, le=10**12)


class Observation(BaseModel):
    """A full depth snapshot or a native bar open with prior completed volume."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    at: _TS
    bids: list[tuple[_Price, _Size]] = Field(default_factory=list, max_length=100)
    asks: list[tuple[_Price, _Size]] = Field(default_factory=list, max_length=100)
    spot: _Price | None = None
    iv: _Price | None = None
    open: _Price | None = None
    prior_volume: Annotated[int, Field(strict=True, ge=0, le=10**10)] | None = None
    route: _Route | None = None
    target: int | None = Field(default=None, strict=True, ge=-(10**8), le=10**8)
    decided_at: _TS | None = None

    @model_validator(mode="after")
    def _causal(self):
        if (self.target is None) != (self.decided_at is None) or (self.decided_at and self.decided_at >= self.at):
            raise ValueError("Pair every target with a decision strictly before the observation")
        if self.open is not None:
            if self.bids or self.asks or self.prior_volume is None:
                raise ValueError("Bar opens require prior_volume and no book levels")
        elif not self.bids or not self.asks or self.prior_volume is not None:
            raise ValueError("Supply both sides of a complete depth snapshot")
        else:
            prices = [p for p, _ in self.bids[::-1] + self.asks]
            if sorted(set(prices)) != prices:
                raise ValueError("Use unique, uncrossed book levels, best first")
        return self


class _VenueEvent(BaseModel):
    """One exchange event, optionally ordered within a nanosecond."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    at: _TS
    sequence: int | None = Field(default=None, strict=True, ge=0, lt=2**63)
    size: _Size

    def _key(self):
        return self.at, self.sequence or 0


def _in_order(previous, event):
    if previous.at != event.at:
        return previous.at < event.at
    return previous.sequence is not None and event.sequence is not None and previous.sequence < event.sequence


class Print(_VenueEvent):
    """An observed aggressor trade on the same venue as the depth snapshot."""

    price: _Price
    aggressor: Literal["buyer", "seller"]


class _AheadCancellation(_VenueEvent):
    """Confirmed reduction of an older displayed order at the resting price."""


class PassiveOrder(BaseModel):
    """Post at the displayed best bid or ask until the cancel reaches the venue."""

    model_config = ConfigDict(extra="forbid")
    trades: list[Print] = Field(min_length=1, max_length=50000)
    ahead_cancellations: list[_AheadCancellation] = Field(default_factory=list, max_length=50000)
    cancel_at: _TS
    cancel_sequence: int | None = Field(default=None, strict=True, ge=0, lt=2**63)
    latency_ns: int = Field(strict=True, ge=0, le=10**12)

    def _before_cancel(self, event):
        arrival = self.cancel_at + self.latency_ns
        if event.at != arrival:
            return event.at < arrival
        if self.cancel_sequence is None or event.sequence is None or event.sequence == self.cancel_sequence:
            raise ValueError("Supply distinct venue sequences for a cancellation and any simultaneous events")
        return event.sequence < self.cancel_sequence

    def _eligible_prints(self, row: Observation):
        """Apply confirmed withdrawals in event order, without creating volume."""
        if not self.ahead_cancellations:
            # Nautilus tracks the entire queue in the ordinary trades-only case.
            for trade in self.trades:
                if trade.at != self.cancel_at + self.latency_ns or self._before_cancel(trade):
                    yield trade
            return
        buy = row.target > 0
        price, ahead = (row.bids if buy else row.asks)[0]
        opposing = "seller" if buy else "buyer"
        end = self.cancel_at + self.latency_ns
        previous = None
        for event in merge(self.trades, self.ahead_cancellations, key=_VenueEvent._key):
            if previous and not _in_order(previous, event):
                raise ValueError("Supply ordered cancellations and distinct venue sequences for tied events")
            previous = event
            if isinstance(event, _AheadCancellation):
                if event.at <= row.at or not self._before_cancel(event) or event.size > ahead:
                    raise ValueError("Check ahead cancellation time, priority and remaining displayed size")
                ahead -= event.size
                continue
            trade = event
            if trade.at > end:
                yield trade  # Advance the venue clock past the cancel acknowledgement.
            elif self._before_cancel(trade) and trade.aggressor == opposing:
                used = min(ahead, trade.size) if trade.price == price else 0
                ahead -= used
                if not ahead and trade.size > used:
                    yield trade.model_copy(update={"size": trade.size - used})


class Settlement(BaseModel):
    """Underlying fixing published before the option's settlement cutoff."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    at: _TS
    spot: _Price
    delivery: Literal["physical", "cash"]


class Roll(BaseModel):
    """Reopen the outgoing futures exposure on a later, separately quoted expiry."""

    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    expiration: _TS
    observations: list[Observation] = Field(min_length=1, max_length=50000)


class ExecutionRequest(BaseModel):
    """No executable user code, broker identifiers or external destinations."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    broker: BrokerReference | None = None
    passive: PassiveOrder | None = None
    route: _Route | None = None
    settlement: Settlement | None = None
    rolls: list[Roll] = Field(default_factory=list, max_length=32)
    _opening: int = PrivateAttr(default=0)
    _parents: dict = PrivateAttr(default_factory=dict)
    run_dir: str | None = Field(default=None, min_length=1, max_length=4096)
    source_card_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    symbol: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    kind: Literal["equity", "future", "call", "put"]
    initial_cash: float = Field(gt=0, le=1e12)
    tick: float = Field(ge=0.00000001, le=10000)
    fee_per_unit: float = Field(ge=0, le=10000)
    fee_periods: list[_TapeTerms] | None = Field(default=None, min_length=1, max_length=100)
    month_to_date_shares: int = Field(default=0, ge=0, le=10**12, strict=True)
    multiplier: int = Field(default=1, strict=True, ge=1, le=100000)
    underlying: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    strike: _Price | None = None
    expiration: _TS | None = None
    portfolio_margin: PortfolioMargin | None = None
    margin: float | None = Field(default=None, gt=0, le=1)
    participation: float = Field(default=1, gt=0, le=1)
    slippage_bps: float = Field(default=0, ge=0, lt=10000)
    impact: float = Field(default=0, ge=0, le=1)
    observations: list[Observation] = Field(min_length=1, max_length=50000)

    @model_validator(mode="after")
    def _validate(self):
        if self.fee_periods:
            if self.kind != "equity" or self.fee_per_unit:
                raise ValueError("Dated fees require US equities and fee_per_unit=0")
            dates = [p.effective for p in self.fee_periods]
            first = _trading_day(self.observations[0].at)
            if dates != sorted(set(dates)) or dates[0] > first:
                raise ValueError("Fee periods must cover the tape in date order")
            if self.passive and any(_trading_day(t.at) != first for t in self.passive.trades):
                raise ValueError("Split passive orders at the local trading day for dated fees")
        elif self.month_to_date_shares:
            raise ValueError("Month-to-date shares require fee_periods")
        per_venue = any(row.route for row in self.observations)
        if per_venue and (self.route or not all(row.route for row in self.observations) or self.kind != "equity"):
            raise ValueError("Supply a route on every equity snapshot or once for the whole tape")
        if any(row.route for roll in self.rolls for row in roll.observations):
            raise ValueError("Per-snapshot routes require cash equities")
        if (self.route or per_venue) and (self.run_dir or self.rolls or self.observations[0].open is not None):
            raise ValueError("Routing requires an explicit single-instrument depth tape")
        if self.portfolio_margin and self.kind not in ("call", "put"):
            raise ValueError("Portfolio margin requires an option")
        for row in self.observations:
            if self.portfolio_margin:
                if not row.spot or not row.iv:
                    raise ValueError("Supply contemporaneous spot and iv on each option observation")
            elif row.spot or row.iv:
                raise ValueError("Spot and iv require portfolio_margin")
        if self.passive:
            row = self.observations[0]
            if len(self.observations) != 1 or not row.bids or not row.target or self.rolls or self.settlement:
                raise ValueError("Use one initial depth and one nonzero target for passive execution")
            end = self.passive.cancel_at + self.passive.latency_ns
            previous = None
            for trade in self.passive.trades:
                if trade.at <= row.at or decimal(trade.price) % decimal(self.tick):
                    raise ValueError("Supply ordered, tick-aligned aggressor prints after the book")
                if previous and not _in_order(previous, trade):
                    raise ValueError("Supply ordered prints and distinct venue sequences for tied events")
                previous = trade
            last = self.passive.trades[-1].at
            if self.passive.cancel_at <= row.at or end >= last or self.expiration and last >= self.expiration:
                raise ValueError("Cover cancellation arrival within the pre-expiry trade history")
            if self.passive.ahead_cancellations or any(t.at == end for t in self.passive.trades):
                # Reject inconsistent evidence before creating the simulated venue.
                deque(self.passive._eligible_prints(row), maxlen=0)
        if self.settlement:
            if self.kind not in ("call", "put") or not self.expiration or self.underlying == self.symbol:
                raise ValueError("Supply a distinct underlying for an expiring option")
            if not self.observations[-1].at < self.settlement.at < self.expiration:
                raise ValueError("The fixing must follow the last order and precede expiry")
        if self.rolls:
            if self.kind != "future" or not self.expiration:
                raise ValueError("Only dated futures support rolling")
            prior, expiry, names = self.observations, self.expiration, {self.symbol}
            if sum(len(r.observations) for r in self.rolls) + len(prior) > 50000:
                raise ValueError("Split long contract histories")
            for roll in self.rolls:
                first = roll.observations[0]
                if roll.symbol in names or roll.expiration <= expiry or first.at < prior[-1].at:
                    raise ValueError("Roll forward to a distinct, later contract after the close leg")
                if prior[-1].target != 0 or first.target is not None:
                    raise ValueError("Close to zero before rolling. The next opening size is inherited.")
                prior, expiry = roll.observations, roll.expiration
                names.add(roll.symbol)
        if self.run_dir is not None:
            if (
                self.kind != "equity"
                or not self.source_card_sha256
                or any(r.target is not None for r in self.observations)
            ):
                raise ValueError("Use a pinned US stock run and omit explicit tape targets")
        elif self.source_card_sha256 or not any(r.target is not None for r in self.observations):
            raise ValueError("Supply a dated target or select a pinned run")
        if self.kind == "equity":
            if self.multiplier != 1 or self.expiration or self.underlying:
                raise ValueError("Use native shares for equity")
        elif not self.underlying or not self.expiration or "multiplier" not in self.model_fields_set:
            raise ValueError("Supply underlying, multiplier and expiration for contracts")
        if (self.kind in ("call", "put")) != bool(self.strike) or (self.kind == "future") != bool(self.margin):
            raise ValueError("Specify strike only for options and margin only for futures")
        if self.expiration and self.observations[-1].at >= self.expiration:
            raise ValueError("Use pre-expiry data. Expiry and exercise require separate settlement.")
        if any(decimal(value).normalize().as_tuple().exponent < -8
               for value in (self.fee_per_unit, self.tick, self.initial_cash)):
            raise ValueError("Use at most 8 decimal places for fees, tick and starting balance")
        if sum(len(row.bids) + len(row.asks) for row in self.observations) > 200000:
            raise ValueError("Split large depth histories into smaller tapes")
        previous = 0
        venue_times = {}
        depth = self.observations[0].open is None
        if depth and (self.impact or self.slippage_bps or self.participation != 1):
            raise ValueError("Depth uses the observed ladder directly. Remove bar price and volume adjustments.")
        for row in self.observations:
            if row.at <= previous or (row.open is None) != depth:
                raise ValueError("Supply a single feed type in strictly increasing nanosecond order")
            if self.kind != "future" and not self.settlement and (row.target or 0) < 0:
                raise ValueError("Short targets require futures or explicit option settlement")
            if any(decimal(p) % decimal(self.tick) for p, _ in row.bids + row.asks):
                raise ValueError("Book price is off the instrument tick grid")
            route = row.route or self.route
            if route:
                if row.target is not None:
                    arrival = row.decided_at + route.latency_ns
                    if arrival > row.at or venue_times.get(route.venue, 0) >= arrival:
                        raise ValueError("Execute at the first available venue snapshot at or after arrival")
                venue_times[route.venue] = row.at
            previous = row.at
        return self


def _levels(req, row, change):
    if row.open is None:
        return row.bids, row.asks
    cap = market_cap(row.prior_volume, req.participation, 1)
    if not cap:
        return [], []
    tick = decimal(req.tick)

    def price(direction):
        return _execution_tick(
            row.open, direction, req.slippage_bps, min(abs(change), cap), row.prior_volume, req.impact, tick
        )

    bid, ask = price(-1), price(1)
    if bid <= 0:
        raise ValueError("Execution assumptions imply a nonpositive bid")
    return [(bid, cap)], [(ask, cap)]


def _bar_price_difference(parent, row, order, minute_price):
    """Decompose comparable per-share price differences in quote currency."""
    if (row.open is None or not parent.get("daily_open") or not parent["daily_fill"]
            or not order.get("filled") or parent["submitted"] * order["requested"] <= 0):
        return None
    daily_open, daily_fill = decimal(parent["daily_open"]), decimal(parent["daily_price"])
    minute_open = decimal(row.open)
    return {
        "open_change": str(minute_open - daily_open),
        "daily_execution": str(daily_fill - daily_open),
        "minute_execution": str(minute_price - minute_open),
        "fill_change": str(minute_price - daily_fill),
    }


def _simulate(req, streaming):
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.backtest.models import FeeModel, PerContractFeeModel
    from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
    from nautilus_trader.model.currencies import USD
    from nautilus_trader.model.data import (
        BookOrder,
        InstrumentClose,
        OrderBookDelta,
        OrderBookDeltas,
        TradeTick,
    )
    from nautilus_trader.accounting.margin_models import StandardMarginModel
    from nautilus_trader.model.enums import (
        AggressorSide,
        InstrumentCloseType,
        AccountType,
        AssetClass,
        BookAction,
        BookType,
        OmsType,
        OptionKind,
        PositionSide,
        OrderSide,
        TimeInForce,
    )
    from nautilus_trader.model.identifiers import InstrumentId, Symbol, TradeId, Venue
    from nautilus_trader.model.instruments import Equity, FuturesContract, IndexInstrument, OptionContract
    from nautilus_trader.model.objects import Currency, Money, Price, Quantity
    from nautilus_trader.trading.strategy import Strategy

    venue, symbol = Venue("SIM"), Symbol(req.symbol)
    iid = InstrumentId(symbol, venue)
    precision = max(0, -decimal(req.tick).normalize().as_tuple().exponent)
    # PerContractFeeModel takes Money *before* multiplying by quantity.
    # Keep sub-cent USD locally, without replacing the process-wide USD
    # registration. The venue and all legs must share this exact currency.
    currency = USD
    if any(p.fee_decimals > 2 for p in req.fee_periods or ()) or any(
        decimal(v).normalize().as_tuple().exponent < -2
        for v in (req.fee_per_unit, req.tick, req.initial_cash)
    ):
        currency = Currency("USD_SIM", 8, USD.iso4217, USD.name, USD.currency_type)
    starting = Money(req.initial_cash, currency)
    if starting.as_decimal() != decimal(req.initial_cash):
        raise ValueError("Starting balance loses precision at this account size")
    args = dict(
        instrument_id=iid,
        raw_symbol=symbol,
        currency=currency,
        price_precision=precision,
        price_increment=Price(req.tick, precision),
        lot_size=Quantity.from_int(1),
        ts_event=0,
        ts_init=0,
    )
    if req.kind == "equity":
        instrument = Equity(**args)
    else:
        args.update(
            underlying=req.underlying,
            multiplier=Quantity.from_int(req.multiplier),
            activation_ns=0,
            expiration_ns=req.expiration,
        )
        if req.kind == "future":
            instrument = FuturesContract(
                **args, asset_class=AssetClass.INDEX, margin_init=decimal(req.margin), margin_maint=decimal(req.margin)
            )
        else:
            instrument = OptionContract(
                **args,
                asset_class=AssetClass.EQUITY,
                option_kind=OptionKind.CALL if req.kind == "call" else OptionKind.PUT,
                strike_price=Price(req.strike, 8),
            )
    rows = {r.at: r for r in req.observations}
    fills, orders = [], []
    short_option = req.settlement and any((r.target or 0) < 0 for r in req.observations)

    charges = None
    if req.fee_periods:
        charges = OrderFees(req.fee_periods, req.month_to_date_shares, req.observations[0].at)
        pending_costs = deque()

        class ScheduledFees(FeeModel):
            def get_commission(self, order, fill_qty, fill_px, instrument):
                # The exchange can price several levels before delivering
                # their fill callbacks. Capture each delta at pricing time.
                previous = charges.components if charges.size else {}
                charge = charges.fill(int(fill_qty), fill_px.as_decimal())
                pending_costs.append({
                    name: str(amount - previous.get(name, 0))
                    for name, amount in charges.components.items()
                })
                return Money(charge, currency)

        fee_model = ScheduledFees()
    else:
        fee_model = PerContractFeeModel(Money(req.fee_per_unit, currency))

    margin_model = StandardMarginModel()

    class Targets(Strategy):
        position = req._opening
        carry = 0
        passive_order = None
        # Signed contract cash flows plus current marked inventory give
        # equity for both futures (variation P&L) and premium-paid options.
        net = decimal(req.initial_cash)

        liquidating = False

        def _reserve(self, row, position):
            if req.portfolio_margin is None:
                return decimal(req.strike) * abs(position) * req.multiplier
            years = (req.expiration - row.at) / (365 * 86400 * 10**9)
            leg = Exposure(req.underlying, req.kind, req.strike, years,
                           row.spot, row.iv, position * req.multiplier)
            _, hold = stress_margin([leg], req.portfolio_margin)
            return decimal(hold)

        def _breach(self, row):
            pos = self.position
            if not pos or req.kind == "equity" or (req.kind != "future" and pos > 0):
                return False
            if self.liquidating:
                return True
            mark = row.open or (row.bids if pos > 0 else row.asks)[0][0]
            equity = self.net + pos * decimal(mark) * req.multiplier
            if req.kind == "future":
                hold = margin_model.calculate_margin_maint(
                    instrument, PositionSide.LONG if pos > 0 else PositionSide.SHORT,
                    Quantity.from_int(abs(pos)), Price(float(mark), precision), decimal(1)
                ).as_decimal()
            else:
                hold = self._reserve(row, pos)
            return equity < hold

        def _funded(self, row, delta, levels, size, bid, ask):
            if not size:
                return True
            direction = 1 if delta > 0 else -1
            after = self.position + direction * size
            remaining = size
            cost = decimal(0)
            for price, depth in levels:
                taken = min(remaining, depth)
                cost += decimal(price) * taken * req.multiplier
                remaining -= taken
                if not remaining:
                    break
            if req.kind != "equity" and (
                not after or (after * self.position > 0 and abs(after) < abs(self.position))
            ):
                return True  # Never trap a participant in a losing position.
            if req.kind == "equity" and direction > 0:
                # The venue checks the submitted limit on the entire IOC.
                # Reserve its fee too. Fills still book the actual sweep.
                cost = size * decimal(price)
            fees = size * decimal(req.fee_per_unit)
            if charges:
                fees = charges.prepare(row.at, "buy" if direction > 0 else "sell", size, cost,
                                       orders[-1].get("venue"))
                orders[-1].update(fee_effective=charges.period.isoformat(), month_to_date_before=charges.volume,
                                  commission_per_share=charges.params["us_terms"]["commission_per_share"])
            free = self.net - direction * cost - fees
            if req.kind == "equity":
                if free < 0:
                    orders[-1].update(submitted=0, rejected="insufficient_cash",
                                      required=str(direction * cost + fees), available=str(self.net))
                    return False
                return True
            # A sweep cannot finance itself by marking all inventory at
            # the last (worst) level it consumes. Use the exit-side quote.
            mark = decimal(bid if after > 0 else ask)
            equity = free + after * mark * req.multiplier
            if req.kind == "future":
                required = margin_model.calculate_margin_init(
                    instrument, Quantity.from_int(abs(after)),
                    Price(float(max(ask, price)), precision), decimal(1)
                ).as_decimal()
                available = equity
            elif after < 0:
                required = self._reserve(row, after)
                if req.portfolio_margin:
                    required *= decimal(req.portfolio_margin.initial_factor)
                available = equity
            else:
                # Mixed long/short requests use a margin venue. Long premiums
                # must still be fully funded on the cash basis.
                required, available = cost, self.net - fees
            if available < required:
                orders[-1].update(submitted=0, rejected="insufficient_collateral",
                                  required=str(required), available=str(available))
                return False
            return True

        def _cancel(self, event):
            if self.passive_order.is_open:
                self.cancel_order(self.passive_order)

        def on_order_canceled(self, event):
            """Record the venue acknowledgement, including partial fills."""
            if req.passive:
                orders[-1]["cancelled_at"] = str(event.ts_event)
                orders[-1]["cancelled"] = orders[-1]["submitted"] - orders[-1]["filled"]

        def on_start(self):
            """Subscribe to the simulation venue only."""
            self.subscribe_order_book_deltas(iid, book_type=BookType.L2_MBP)

        def on_order_book_deltas(self, update):
            """Submit the committed target against visible depth."""
            row = rows[update.ts_event]
            self.carry = self.position
            self.liquidating = self._breach(row)
            target = 0 if self.liquidating else row.target
            if target is None or target == self.position:
                return
            delta = target - self.position
            bids, asks = _levels(req, row, delta)
            side = OrderSide.BUY if delta > 0 else OrderSide.SELL
            levels = asks if delta > 0 else bids
            size = min(abs(delta), sum(q for _, q in levels))
            if req._parents and delta < 0:
                size = min(size, self.position)
            orders.append(dict(at=str(row.at), requested=delta, submitted=size, filled=0))
            route = row.route or req.route
            if route:
                orders[-1]["venue"] = route.venue
                if not self.liquidating:
                    orders[-1].update(sent_at=str(row.decided_at), arrived_at=str(row.decided_at + route.latency_ns))
            if self.liquidating:
                orders[-1]["reason"] = "margin_liquidation"
            if req.passive:
                price, ahead = (bids if delta > 0 else asks)[0]
                if not self._funded(row, delta, [(price, abs(delta))], abs(delta), bids[0][0], asks[0][0]):
                    return
                orders[-1].update(submitted=abs(delta), ahead=ahead, cancel_at=str(req.passive.cancel_at))
                self.passive_order = self.order_factory.limit(
                    iid, side, Quantity.from_int(abs(delta)), Price(float(price), precision), post_only=True
                )
                self.submit_order(self.passive_order)
                self.clock.set_time_alert_ns("cancel", req.passive.cancel_at + req.passive.latency_ns, self._cancel)
            elif size:
                # The order limit and the cash reserve must refer to the
                # same last required level, including risk-reducing exits.
                remaining = size
                for index, (_, depth) in enumerate(levels):
                    remaining -= depth
                    if remaining <= 0:
                        levels = levels[:index + 1]
                        break
                if not self._funded(row, delta, levels, size, bids[0][0], asks[0][0]):
                    return
                self.submit_order(
                    self.order_factory.limit(
                        iid,
                        side,
                        Quantity.from_int(size),
                        Price(float(levels[-1][0]), precision),
                        time_in_force=TimeInForce.IOC,
                    )
                )

        def on_order_filled(self, event):
            """Record the exchange fill at its native price."""
            if req.settlement and event.ts_event >= req.expiration:
                return
            side = 1 if event.order_side == OrderSide.BUY else -1
            qty = int(event.last_qty)
            self.position += side * qty
            self.net -= side * qty * event.last_px.as_decimal() * req.multiplier + event.commission.as_decimal()
            orders[-1]["filled"] += qty
            fills.append(
                dict(
                    at=str(event.ts_event),
                    quantity=side * qty,
                    price=str(event.last_px),
                    fee=str(event.commission.as_decimal()),
                )
            )

            if charges:
                fills[-1]["components"] = pending_costs.popleft()
                orders[-1].update(fee=str(charges.charged),
                                  fee_components={k: str(v) for k, v in charges.components.items()})
            if "venue" in orders[-1]:
                fills[-1]["venue"] = orders[-1]["venue"]

        def on_order_rejected(self, event):
            """Retain the terminal refusal on its order."""
            orders[-1]["rejected"] = str(event.reason)

        on_order_denied = on_order_rejected

    config = BacktestEngineConfig(logging=LoggingConfig(bypass_logging=True), run_analysis=False)
    engine = BacktestEngine(config=config)
    try:
        engine.add_venue(
            venue,
            OmsType.NETTING,
            AccountType.MARGIN if req.kind == "future" or req._opening or short_option else AccountType.CASH,
            [starting],
            base_currency=currency,
            book_type=BookType.L2_MBP,
            liquidity_consumption=True,
            queue_position=req.passive is not None and not req.passive.ahead_cancellations,
            fee_model=fee_model,
        )
        engine.add_instrument(instrument)
        if req.settlement:
            name = Symbol(req.underlying)
            under = InstrumentId(name, venue)
            terms = dict(
                instrument_id=under,
                raw_symbol=name,
                currency=currency,
                price_precision=8,
                price_increment=Price(1e-8, 8),
                ts_event=0,
                ts_init=0,
            )
            engine.add_instrument(
                IndexInstrument(**terms, size_precision=0, size_increment=Quantity.from_int(1))
                if req.settlement.delivery == "cash"
                else Equity(**terms, lot_size=Quantity.from_int(1))
            )
        strategy = Targets()
        engine.add_strategy(strategy)
        batch = []
        for index, row in enumerate(req.observations):
            ts = row.at
            deltas = [OrderBookDelta.clear(iid, 1, ts, ts)]
            # A bar's impact depends on the actual remaining inventory. A
            # committed target is submitted once, immediately on this snapshot.
            target = 0 if req.impact and strategy._breach(row) else row.target
            change = (target or 0) - strategy.position
            bids, asks = _levels(req, row, change)
            levels = [
                (side, p, q) for side, ladder in ((OrderSide.BUY, bids), (OrderSide.SELL, asks)) for p, q in ladder
            ]
            for j, (side, price, size) in enumerate(levels, 1):
                order = BookOrder(side, Price(float(price), precision), Quantity.from_int(size), j)
                deltas.append(OrderBookDelta(iid, BookAction.ADD, order, 128 if j == len(levels) else 0, j + 1, ts, ts))
            batch.append(OrderBookDeltas(iid, deltas))
            last = index + 1 == len(rows)
            if (
                last
                or (streaming and len(batch) >= min(128, max(1, len(rows) // 2)))
                or (req.impact and (req.kind != "equity" or row.target is not None))
            ):
                engine.add_data(batch)
                if last and req.settlement:
                    fixing = req.settlement
                    # The underlying is a non-traded fixing with an empty book.
                    engine.add_data([OrderBookDelta.clear(under, 1, fixing.at, fixing.at)])
                    engine.add_data(
                        [
                            TradeTick(
                                under,
                                Price(fixing.spot, 8),
                                Quantity.from_int(1),
                                AggressorSide.NO_AGGRESSOR,
                                TradeId("fix"),
                                fixing.at,
                                fixing.at,
                            )
                        ]
                    )
                    engine.add_data(
                        [
                            InstrumentClose(
                                iid,
                                Price(0, precision),
                                InstrumentCloseType.CONTRACT_EXPIRED,
                                req.expiration,
                                req.expiration,
                            )
                        ]
                    )
                if req.passive:
                    trades = [
                        TradeTick(
                            iid,
                            Price(t.price, precision),
                            Quantity.from_int(t.size),
                            AggressorSide.BUYER if t.aggressor == "buyer" else AggressorSide.SELLER,
                            TradeId(str(i)),
                            t.at,
                            t.at,
                        )
                        for i, t in enumerate(req.passive._eligible_prints(row))
                    ]
                    if streaming:
                        step = min(128, max(1, len(trades) // 2))
                        engine.add_data_iterator("prints", (trades[i : i + step] for i in range(0, len(trades), step)))
                    else:
                        engine.add_data(trades)
                engine.run(end=req.passive.trades[-1].at if req.passive else None, streaming=streaming or not last)
                engine.clear_data()
                batch = []
        if req.passive and strategy.passive_order is not None and strategy.passive_order.is_open:
            raise ValueError("Cancel was not acknowledged within the tape")
        if streaming:
            engine.end()
        if charges and pending_costs:
            raise ValueError("Unmatched scheduled fee calculation in execution replay")
        balance = engine.cache.account_for_venue(venue).balance_total(currency)
        result = dict(fills=fills, orders=orders, position=strategy.position, balance=str(balance.as_decimal()))
        if strategy.liquidating and strategy.position and not req.settlement:
            result["liquidation_pending"] = True
        if req.kind == "future":
            result["before_last"] = strategy.carry
        if req.settlement:
            if engine.cache.positions_open(instrument_id=iid):
                raise ValueError("Exchange failed to settle the expiring instrument")
            legs = [
                dict(
                    symbol=p.instrument_id.symbol.value,
                    quantity=int(e.last_qty) * (1 if e.order_side == OrderSide.BUY else -1),
                    price=str(e.last_px),
                    at=str(e.ts_event),
                    fee=str(e.commission.as_decimal()),
                )
                for p in engine.cache.positions()
                for e in p.events
                if e.ts_event == req.expiration
            ]
            legs.sort(key=lambda leg: leg["symbol"])
            delivered = sum(leg["quantity"] for leg in legs if leg["symbol"] == req.underlying)
            itm = any(decimal(leg["price"]) > 0 for leg in legs)
            status = (
                "flat"
                if not strategy.position
                else "expired"
                if not itm
                else "exercise"
                if strategy.position > 0
                else "assignment"
            )
            if strategy.position and not legs:
                raise ValueError("Missing option settlement legs")
            # A margin venue reports realized P&L while cash venues debit
            # stock purchases. Project the exchange's actual delivery legs
            # onto one cash basis for both long and assigned contracts.
            cash = decimal(req.initial_cash)
            for fill in fills + legs:
                multiplier = 1 if fill.get("symbol") == req.underlying else req.multiplier
                principal = decimal(fill["price"]) * fill["quantity"] * multiplier
                cash -= (money(principal) if currency == USD else principal) + decimal(fill["fee"])
            if cash < 0 or cash + delivered * decimal(fixing.spot) < 0:
                raise ValueError("Insufficient cash for option settlement. Reduce contracts or fund delivery.")
            result.update(
                position=0,
                venue_balance=result["balance"],
                balance=str(cash),
                settlement=dict(
                    status=status,
                    contracts=strategy.position,
                    delivered=delivered,
                    spot=fixing.spot,
                    equity=str(money(cash + delivered * decimal(fixing.spot))),
                    delivery=fixing.delivery,
                    legs=legs,
                ),
            )
        if req._parents:
            # NT matches the signed deltas. Opening shares were already bought
            # by the daily account. Expose only this instrument's cash flow.
            net = sum((-decimal(f["price"]) * f["quantity"] - decimal(f["fee"]) for f in fills), decimal(0))
            by_time = {int(o["at"]): o for o in orders}
            prices, fees = {}, {}
            for fill in fills:
                ts = int(fill["at"])
                prices[ts] = prices.get(ts, 0) + abs(fill["quantity"]) * decimal(fill["price"])
                fees[ts] = fees.get(ts, 0) + decimal(fill["fee"])
            comparison = []
            for ts, parent in req._parents.items():
                order = by_time.get(ts, {})
                minute_price = prices[ts] / order["filled"] if order.get("filled") else None
                comparison.append(
                    dict(
                        **{**parent, "at": str(ts)},
                        minute_requested=order.get("requested", 0),
                        minute_submitted=order.get("submitted", 0),
                        minute_fill=order.get("filled", 0),
                        minute_open=rows[ts].open,
                        minute_price=str(minute_price) if minute_price is not None else None,
                        price_difference=_bar_price_difference(parent, rows[ts], order, minute_price),
                        minute_fee=str(fees.get(ts, 0)),
                    )
                )
            result.update(
                sizing_equal=all(r["submitted"] == r["minute_requested"] for r in comparison),
                submitted_equal=all(
                    r["submitted"] == (1 if r["minute_requested"] > 0 else -1) * r["minute_submitted"]
                    for r in comparison
                ),
                fills_equal=all(
                    r["daily_fill"] == r["minute_fill"]
                    and (not r["daily_fill"] or r["submitted"] * r["minute_requested"] > 0)
                    for r in comparison
                ),
                prices_equal=all(
                    (not r["daily_fill"] and not r["minute_fill"])
                    or (bool(r["daily_fill"] and r["minute_fill"])
                        and decimal(r["daily_price"]) == decimal(r["minute_price"]))
                    for r in comparison
                ),
                fees_equal=all(
                    decimal(r["daily_fee"] or 0) == decimal(r["minute_fee"]) for r in comparison
                ),
                opening_position=req._opening,
                comparison=comparison,
                net_cash_flow=str(net),
                balance=str(decimal(req.initial_cash) + net),
            )
        return result
    finally:
        engine.dispose()


def _run(req, streaming):
    result = _simulate(req, streaming)
    if not req.rolls:
        return result
    legs, outgoing = [], req
    for roll in req.rolls:
        carry = result["before_last"]
        if result["orders"] and result["orders"][-1].get("reason") == "margin_liquidation":
            raise ValueError("Forced liquidation prevents roll entry. Reassess collateral.")
        if not carry and any(o.get("rejected") == "insufficient_collateral" for o in result["orders"]):
            raise ValueError("Insufficient collateral before roll. Reduce contracts or fund the account.")
        if result["position"] or not carry:
            raise ValueError("Roll requires an existing position and a fully filled exit")
        if decimal(result["balance"]) <= 0:
            raise ValueError("Insufficient collateral for roll entry. Reduce contracts or fund the account.")
        first, *rest = roll.observations
        incoming = Observation.model_validate(
            dict(first.model_dump(), target=carry, decided_at=outgoing.observations[-1].decided_at)
        )
        spec = req.model_dump(exclude={"observations", "rolls"})
        if decimal(float(result["balance"])) != decimal(result["balance"]):
            raise ValueError("Roll balance loses precision at this account size")
        outgoing_spec = ExecutionRequest(
            **{
                **spec,
                "initial_cash": float(result["balance"]),
                "symbol": roll.symbol,
                "expiration": roll.expiration,
                "observations": [incoming, *rest],
            }
        )
        next_result = _simulate(outgoing_spec, streaming)
        entry = next_result["orders"][0]
        if entry.get("rejected") == "insufficient_collateral":
            raise ValueError("Insufficient collateral for roll entry. Reduce contracts or fund the account.")
        if entry["filled"] != abs(carry):
            raise ValueError("Roll entry only partially filled. Reduce size or choose a more liquid session.")
        legs.append(
            dict(
                outgoing=outgoing.symbol,
                incoming=roll.symbol,
                contracts=carry,
                close_at=str(outgoing.observations[-1].at),
                open_at=str(first.at),
                balance_after_close=result["balance"],
            )
        )
        for key in ("orders", "fills"):
            result[key] = [dict(symbol=req.symbol, **r) if "symbol" not in r else r for r in result[key]]
            result[key].extend(dict(symbol=roll.symbol, **r) for r in next_result[key])
        for key in ("before_last", "balance", "position"):
            result[key] = next_result[key]
        result.pop("liquidation_pending", None)
        if next_result.get("liquidation_pending"):
            result["liquidation_pending"] = True
        outgoing = outgoing_spec
    result.update(rolls=legs, active_symbol=outgoing.symbol)
    return result


def compare_execution(request):
    """Replay identical observations in batch and incremental engine modes.

    Args:
        request: Validated, time-ordered market data and prior targets.

    Returns:
        Both signed execution journals and the first unequal field.

    Raises:
        ValueError: The optional simulator is unavailable.
    """
    try:
        import nautilus_trader
    except ImportError as exc:
        raise ValueError("Install vibe-trading-ai[execution] with Python 3.12+ and restart the server") from exc
    if request.run_dir and not request._parents:
        raise ValueError("Project the linked daily orders before simulation")
    tape = request.model_copy(update={"broker": None}) if request.broker else request
    batch = _run(tape, False)
    incremental = _run(tape, True)
    differences = sorted(
        k for k in batch.keys() | incremental.keys() if k not in batch or k not in incremental or batch[k] != incremental[k]
    )
    evidence = {}
    if request.broker:
        check = reconcile(request, batch)
        evidence = dict(simulation_identical=batch == incremental, broker_check=check)
        differences.extend("broker." + k for k in check["differences"])
    omit = {"broker"} if request.broker is None else set()
    if not request.fee_periods:
        omit.update(("fee_periods", "month_to_date_shares"))
    payload = request.model_dump(exclude=omit)
    if request.broker and request.broker.fills:
        for fill in payload["broker"]["fills"]:
            if fill["time_basis"] == "execution":
                del fill["time_basis"]
    if request.passive:
        passive = payload["passive"]
        if passive["cancel_sequence"] is None:
            del passive["cancel_sequence"]
        for records in (passive["trades"], passive["ahead_cancellations"]):
            for record in records:
                if record["sequence"] is None:
                    del record["sequence"]
        if not passive["ahead_cancellations"]:
            del passive["ahead_cancellations"]
    return dict(
        kind="execution",
        engine="nautilus_trader",
        version=nautilus_trader.__version__,
        feed="depth" if request.observations[0].bids else "bar_open",
        currency="USD",
        identical=batch == incremental and (request.broker is None or evidence["broker_check"]["status"] == "matched"),
        differences=differences,
        **evidence,
        request_sha256=sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
        batch=batch,
        incremental=incremental,
    )
