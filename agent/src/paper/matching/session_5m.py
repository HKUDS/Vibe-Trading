"""Per-bar cn_a 5-minute session wiring for the paper-trading engine (#1938 phase 2).

The bar-agnostic :class:`~.order_lifecycle.OrderBook` drives one completed 5m
session: orders are submitted once for the day, every continuous bar is a
matching opportunity, and unfilled day orders are canceled at the session
close.  Only ``interval="5m"`` reaches this module; the pt-v1.1 daily path is
untouched.

Phase-2/3 semantics:

- a market order fills in full at the first continuous bar whose fill gates
  pass, at that bar's reference price; a market order blocked by the daily
  price limit is canceled immediately, rather than waiting for another bar;
- a resting limit order (JoinQuant 订单处理) fills in full at its 委托价
  (``order.limit``) once a bar trades through it: a buy needs
  ``bar.low < limit``, a sell needs ``bar.high > limit`` — both strict, so a
  bar that only touches the limit never fills.  On the first continuous bar a
  strictly better reference (buy ``ref < limit``, sell ``ref > limit``) fills
  at that reference, never worse than the limit; at equality the bar rule
  alone decides.  Later bars let only the bar low/high rule decide the
  verdict, so ``path_model`` cannot change a limit fill that the bar trades
  through — it only picks the first-bar marketable *price*;
- the price-limit band and cash gates are anchored on the actual fill price
  (the reference for market/first-bar fills, the 委托价 for bar-low/high
  fills);
- an order that never fills is canceled by ``settle_day`` at session end (15:00
  on a complete session);
- ``fill_model="volume_share"`` (pt-v1.3) caps every order by its OWN share of
  volume — never a shared bar budget.  A market order is capped once by
  ``floor(full continuous-session volume x order_volume_ratio / lot) x lot``
  and takes that cap at the first live bar; any residual is canceled
  immediately with ``canceled_after_volume_cap``.  A zero-cap market order
  still evaluates price bands at that bar before its residual cancel, then
  bypasses financial gates without a zero-quantity fill.  A limit order is
  capped per bar by its share of that bar's volume, fills at its 委托价, waits
  through zero-cap bars, and keeps its residual resting until a later bar or
  the session-end day-order cancel.  ``all_or_none`` keeps the frozen full-fill
  path;
- daily data supplies the prior-close bands and final NAV; the current bar
  reference controls price-limit eligibility, and T+1, board
  lots, fees and corporate-action gates use the same frozen rules as the
  daily path.

Determinism: all served 5m frames share a timestamp-ordered timeline. Orders
at the same timestamp execute in submission order, with a first-live-bar flag
per symbol. Order ids are positional (``pt-<index>``); no clock or randomness
is read.
"""

from __future__ import annotations

from dataclasses import replace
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
from .rules import money, quantize_money
from .schema import CANCELED_REASON_CODE, CanceledOrder, Order, SessionEvent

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


def match_bars(timeline, orders, eligible, *, path_model="bar_median", before_bar=None):
    """Walk live bars chronologically, pricing eligible orders in submission order.

    Args:
        timeline: Timestamp to symbol to OHLCV bar.
        orders: Ordered mapping of order IDs to requests.
        eligible: Check remaining quantity, submission time and cancellation.
        path_model: Intrabar reference price convention.
        before_bar: Apply scheduled cancellations, including on empty timestamps.

    Yields:
        Timestamp, order ID, source bar and matched price. A resting limit
        yields None for its price. The caller applies its liquidity policy
        and commits or rejects the fill before the next order is considered.
    """
    seen = set()
    for timestamp, bars in sorted(timeline.items()):
        if before_bar is not None:
            before_bar(timestamp)
        live = {}
        for symbol, bar in bars.items():
            if float(bar["volume"]) > 0:
                values = (float(bar[k]) for k in ("open", "high", "low", "close"))
                live[symbol] = bar, bar_price(*values, model=path_model)
        for oid, order in orders.items():
            if order.symbol not in live or not eligible(oid, timestamp):
                continue
            bar, price = live[order.symbol]
            if order.limit is not None:
                price = limit_fill_price(order, price, bar, first_bar=oid not in seen)
            seen.add(oid)
            yield timestamp, oid, bar, price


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
    market_caps: dict[str, int] = {}
    lots: dict[str, int] = {}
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
        if volume_share:
            # A market order's cap is computed ONCE from the full continuous-
            # session volume (``SessionBar.volume``), not cumulatively per bar.
            # The 09:30 opening-auction print is not part of that volume — the
            # session assembly drops it — and a short/partial session caps
            # against the volume the provider actually served, so it underfills
            # rather than inventing a full day. Caps are per order; two orders
            # never share one.
            lot = session.rules.lot_size(symbol)
            lots[symbol] = lot
            session_volume = sym_data.session_bars[day.date].volume
            for order_id in order_ids:
                order = by_id[order_id]
                if order.limit is not None:
                    continue
                cap = volume_policy.market_cap(session_volume, ratio, lot)
                market_caps[order_id] = cap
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

    for _, order_id, bar, price in match_bars(
        timeline, {oid: by_id[oid] for oid in active}, eligible,
        path_model=session.path_model, before_bar=cancel_at,
    ):
        if price is None:
            continue
        state = book.get(order_id)
        order = by_id[order_id]
        if volume_share:
            cap = (
                market_caps[order_id]
                if order.limit is None
                else volume_policy.limit_bar_cap(
                    float(bar["volume"]), ratio, lots[order.symbol]))
            if cap <= 0:
                if order.limit is not None:
                    # Too thin for one whole lot: wait for a thicker bar.
                    # (book.fill fails closed on a non-positive cap.)
                    continue
                executable = 0
            else:
                executable = volume_policy.executable_qty(_residual(state), cap)
                if executable <= 0:
                    continue
            result = session._execution(day, order, price, executable)
        else:
            executable = 0
            result = session._execution(day, order, price)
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
        if volume_share and order.limit is None and cap <= 0:
            # Band/limit checks have passed; cancel at this first live bar
            # without booking a zero-quantity fill.
            _cancel_volume_residual(session, day, book, order_id, order)
            continue
        if volume_share:
            fill = book.fill(
                order_id, money(executable), price, volume_cap=money(cap))
        else:
            fill = book.fill(order_id, money(order.qty), price)
        assert result is not None
        session._fill(day.date, order, float(price), fill.qty, result)
        if session.cancel_schedule is not None:
            session.fills[-1] = replace(session.fills[-1], order_id=order_id)
        if volume_share and order.limit is None and _residual(state) > 0:
            # The session-volume basis is fixed for the day, so a market
            # order's residual can never be matched later.
            _cancel_volume_residual(session, day, book, order_id, order)

    _cancel_unfilled(session, day, book, by_id, price_limit_cancels)
    return tuple(book.orders.values())
