"""Match eligible orders in submission order against each observed five-minute bar.

Each symbol has one lot-rounded volume allowance per bar. Only committed
fills consume it. Cancellations precede matching at their timestamp.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Sequence

from . import volume_policy
from .cancellation import (
    CALLER_CANCEL_REASON,
    CancelRequest,
    apply_cancel,
    assign_order_ids,
)
from .order_lifecycle import _ACTIVE_STATUSES, OrderBook, OrderState
from .rules import CN_A_LOT_SHARES, money, quantize_money
from .schema import CANCELED_REASON_CODE, DEFAULT_ORDER_VOLUME_RATIO, CanceledOrder, Order, SessionEvent

if TYPE_CHECKING:
    from .engine import DayPlan, _MatchSession

__all__ = ["VOLUME_CAP_REASON", "match_orders_5m"]

#: pt-v1.3 residual-cancel token for a market order clipped by its volume cap.
#: Deliberately NOT a member of the frozen ``REASON_CODES`` vocabulary.
VOLUME_CAP_REASON = "canceled_after_volume_cap"


def bar_price(open_, high, low, close, model="bar_median") -> Decimal:
    """Price an observed bar at its close or the mean of its two middle prices."""
    if model == "bar_close":
        return quantize_money(money(close))
    prices = sorted(map(money, (open_, high, low, close)))
    return quantize_money((prices[1] + prices[2]) / Decimal(2))


def limit_fill_price(order: Order, ref: Decimal, bar: Any, *, first_bar: bool) -> Decimal | None:
    """The 委托价 execution for a resting limit, or ``None`` while it rests.

    JoinQuant's bar matching triggers on the bar's traded range: a buy needs
    ``bar.low < limit`` and a sell ``bar.high > limit`` (both strict, so a bar
    whose low/high only touches the limit never fills), and the execution is
    the 委托价.  The first continuous bar adds the first-bar marketable rule:
    a strictly better reference fills at that reference, never worse than the
    limit; at equality the bar-low/high rule alone decides.
    """
    limit = money(order.limit)
    low = quantize_money(money(float(bar["low"])))
    high = quantize_money(money(float(bar["high"])))
    if order.side == "buy":
        if first_bar and ref < limit:
            return ref
        return limit if low < limit else None
    if first_bar and ref > limit:
        return ref
    return limit if high > limit else None


@dataclass
class BarLiquidity:
    """Available shares in one symbol's current bar, shared across orders."""

    remaining: int

    def quantity(self, requested, *, partial=True):
        """Return a proposed fill without reserving shares.

        Args:
            requested: Unfilled shares on the order.
            partial: Whether a smaller fill is acceptable.

        Returns:
            Shares that can be booked against this bar.
        """
        if not partial and requested > self.remaining:
            return 0
        return volume_policy.executable_qty(requested, self.remaining)


def match_bars(timeline, orders, eligible, *, path_model="bar_median", before_bar=None, ratio=DEFAULT_ORDER_VOLUME_RATIO):
    """Walk live bars chronologically, pricing eligible orders in submission order.

    Args:
        timeline: Timestamp to symbol to OHLCV bar.
        orders: Ordered mapping of order IDs to requests.
        eligible: Check remaining quantity, submission time and cancellation.
        path_model: Intrabar reference price convention.
        before_bar: Apply scheduled cancellations, including on empty timestamps.
        ratio: Fraction of each bar available to all orders together.

    Yields:
        Timestamp, order ID, shared liquidity and matched price (None for a
        resting limit). Deduct filled shares only after a successful booking.
    """
    seen = set()
    for timestamp, bars in sorted(timeline.items()):
        if before_bar is not None:
            before_bar(timestamp)
        live = {}
        for symbol, bar in bars.items():
            if float(bar["volume"]) > 0:
                values = (float(bar[k]) for k in ("open", "high", "low", "close"))
                cap = volume_policy.limit_bar_cap(bar["volume"], ratio, CN_A_LOT_SHARES)
                live[symbol] = bar, bar_price(*values, model=path_model), BarLiquidity(cap)
        for oid, order in orders.items():
            if order.symbol not in live or not eligible(oid, timestamp):
                continue
            bar, price, liquidity = live[order.symbol]
            if order.limit is not None:
                price = limit_fill_price(order, price, bar, first_bar=oid not in seen)
            seen.add(oid)
            yield timestamp, oid, liquidity, price


def _residual(state: OrderState) -> Decimal:
    return state.request.qty - state.filled_qty


def _reject_order(
    session: "_MatchSession",
    day: "DayPlan",
    order: Order,
    order_id: str,
    code: str,
    detail: str,
    *,
    cancel_qty: float | None = None,
) -> None:
    session._reject(day, order, code, detail, cancel_qty=cancel_qty)
    if session.cancel_schedule is not None:
        session.rejected[-1] = replace(session.rejected[-1], order_id=order_id)
        session.canceled[-1] = replace(session.canceled[-1], order_id=order_id)


def _cancel_volume_residual(
    session: "_MatchSession", day: "DayPlan", book: OrderBook, order_id: str, order: Order
) -> None:
    state = book.cancel_order(order_id, VOLUME_CAP_REASON)
    residual = _residual(state)
    session.canceled.append(
        CanceledOrder(
            trade_date=day.date,
            symbol=order.symbol,
            side=order.side,
            qty=float(residual),
            reason_code=VOLUME_CAP_REASON,
            detail=f"volume cap reached; residual {residual} canceled",
            order_id=order_id if session.cancel_schedule is not None else None,
        )
    )


def _cancel_unfilled(
    session: "_MatchSession", day: "DayPlan", book: OrderBook, by_id: dict[str, Order],
    price_limit_cancels: dict[str, tuple[str, str]],
) -> None:
    for state in book.settle_day():
        order = by_id[state.order_id]
        gate = price_limit_cancels.get(state.order_id)
        caller_cancel = state.cancel_reason == CALLER_CANCEL_REASON
        session.canceled.append(
            CanceledOrder(
                trade_date=day.date,
                symbol=order.symbol,
                side=order.side,
                qty=float(_residual(state)),
                reason_code=(
                    CALLER_CANCEL_REASON if caller_cancel else CANCELED_REASON_CODE
                ),
                detail=(
                    "caller cancel confirmed at session end"
                    if caller_cancel
                    else (
                        f"market order canceled: {gate[0]}; {gate[1]}"
                        if gate
                        else "unfilled day order canceled at session end"
                    )
                ),
                order_id=(
                    state.order_id if session.cancel_schedule is not None else None
                ),
            )
        )


def match_orders_5m(
    session: "_MatchSession", day: "DayPlan", orders: Sequence[Order]
) -> tuple[OrderState, ...]:
    if not orders:
        return ()
    states = assign_order_ids(orders)
    by_id = dict(zip(states, orders, strict=True))
    book = OrderBook(states)

    price_limit_cancels: dict[str, tuple[str, str]] = {}
    volume_share = session.fill_model == "volume_share"
    ratio = session.order_volume_ratio

    active: list[str] = []
    for order_id, order in by_id.items():
        gate = session._day_gate(day, order)
        if gate is not None:
            book.reject(order_id, gate[0])
            _reject_order(session, day, order, order_id, *gate)
            continue
        book.activate(order_id)
        active.append(order_id)

    # One account has one cash ledger: walk timestamps across all symbols,
    # never an entire symbol's day before another symbol's morning.
    timeline: dict[Any, dict[str, Any]] = {}
    for symbol in sorted({by_id[order_id].symbol for order_id in active}):
        sym_data = session.market_data.data[symbol]
        bars = sym_data.bars_5m.get(day.date)
        order_ids = [order_id for order_id in active if by_id[order_id].symbol == symbol]
        if bars is None or bars.empty:
            for order_id in order_ids:
                order = by_id[order_id]
                book.reject(order_id, "suspended")
                _reject_order(
                    session,
                    day,
                    order,
                    order_id,
                    "suspended",
                    f"no 5m continuous bars for {symbol} on {day.date}",
                )
            continue
        for timestamp, bar in bars.iterrows():
            timeline.setdefault(timestamp, {})[symbol] = bar

    cancel_by_time: dict[datetime, list[CancelRequest]] = {}
    for request in session.cancel_schedule or ():
        timeline.setdefault(request.timestamp, {})
        cancel_by_time.setdefault(request.timestamp, []).append(request)
    def cancel_at(timestamp):
        for request in cancel_by_time.get(timestamp, ()):
            session.cancel_results.append(apply_cancel(book, request))

    def eligible(order_id, _timestamp):
        state = book.get(order_id)
        return state is not None and state.status in _ACTIVE_STATUSES

    for _, order_id, liquidity, price in match_bars(
        timeline, {oid: by_id[oid] for oid in active}, eligible,
        path_model=session.path_model, before_bar=cancel_at, ratio=ratio,
    ):
        if price is None:
            continue
        state = book.get(order_id)
        order = by_id[order_id]
        executable = liquidity.quantity(_residual(state), partial=volume_share)
        result = session._execution(day, order, price, executable)
        if isinstance(result, tuple):
            code, detail = result
            if code in {"limit_up", "limit_down"}:
                if order.limit is None:
                    # No later bar may revive a canceled market order.
                    # Pending-cancel is excluded from matching and is
                    # settled to canceled exactly once at day end.
                    book.request_cancel(order_id)
                    price_limit_cancels[order_id] = result
                    session.events.append(SessionEvent(
                        trade_date=day.date, symbol=order.symbol,
                        event_type="price_limit", detail=detail))
                # A blocked limit order remains open until another
                # bar can match it, or it expires at session end.
                continue
            book.reject(order_id, code)
            _reject_order(
                session,
                day,
                order,
                order_id,
                code,
                detail,
                cancel_qty=(
                    float(_residual(state)) if state.filled_qty > 0 else None
                ),
            )
            continue
        if not executable:
            continue
        fill = book.fill(order_id, money(executable), price, volume_cap=money(liquidity.remaining))
        assert result is not None
        session._fill(day.date, order, float(price), fill.qty, result)
        if session.cancel_schedule is not None:
            session.fills[-1] = replace(session.fills[-1], order_id=order_id)
        liquidity.remaining -= executable

    # A partial market order can use later bars, never future volume at an earlier price.
    for oid in active:
        state = book.get(oid)
        if volume_share and by_id[oid].limit is None and state.status in _ACTIVE_STATUSES:
            _cancel_volume_residual(session, day, book, oid, by_id[oid])

    _cancel_unfilled(session, day, book, by_id, price_limit_cancels)
    return tuple(book.orders.values())
