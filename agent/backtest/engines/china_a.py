"""A-share (China mainland) backtest engine.

Market rules:
  - T+1: cannot sell shares bought today
  - No short selling for retail investors
  - Dated ordinary stock and fund limits from the shared price-limit table.
    A new listing's first sessions without a limit are recognized from its
    bars. ST status and the first day of a delisting period or a relisting,
    which has no limit either, are not in the bars and are not applied.
  - Order size: 100-share lots on the main board and ChiNext; at least 200
    shares on the STAR Market and 100 on the Beijing exchange, then 1-share
    steps (odd lots can only be sold, not bought)
  - Commission: ¥5 minimum, 0.025% bilateral
  - Stamp tax: 0.05% sell-side only
  - Transfer fee: 0.001% bilateral
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from backtest.engines.base import BaseEngine, bar_date as _bar_date
from src.paper.price_limits import NO_LIMIT_MARGIN, board, daily_limit, unrestricted_sessions


class ChinaAEngine(BaseEngine):
    """A-share market engine.

    Config keys:
      - commission_rate: default 0.00025 (万2.5)
      - commission_min: default 5.0 (RMB)
      - stamp_tax: default 0.0005 (万5, sell-only)
      - transfer_fee: default 0.00001 (万0.1)
      - slippage: default 0.001
    """

    def __init__(self, config: dict):
        config = {**config, "leverage": 1.0}  # A-shares: no leverage
        super().__init__(config)
        self.commission_rate: float = config.get("commission_rate", 0.00025)
        self.commission_min: float = config.get("commission_min", 5.0)
        self.stamp_tax: float = config.get("stamp_tax", 0.0005)
        self.transfer_fee: float = config.get("transfer_fee", 0.00001)
        self.slippage_rate: float = config.get("slippage", 0.001)

    def can_execute(self, symbol: str, direction: int, bar: pd.Series) -> bool:
        """A-share execution rules.

        Args:
            symbol: Stock code (e.g. 000001.SZ).
            direction: 1 (buy), -1 (short — always blocked), 0 (sell/close).
            bar: Current bar (needs 'close', 'pre_close' or 'pct_chg').

        Returns:
            True if the trade is allowed.
        """
        return china_a_can_execute(self, self, symbol, direction, bar)

    def round_size(self, raw_size: float, price: float) -> float:
        """Round down to the order-size grid of the active symbol's board."""
        minimum, step = _order_grid(self._active_symbol)
        size = int(raw_size / step) * step
        return size if size >= minimum else 0

    def calc_commission(self, size: float, price: float, _direction: int, is_open: bool) -> float:
        """A-share fee structure: commission + stamp tax (sell) + transfer fee.

        ``_direction`` is unused today — reserved for future asymmetric
        long/short fee schedules (margin trading, securities lending).
        """
        notional = size * price
        # Commission: 万2.5, min ¥5
        comm = max(notional * self.commission_rate, self.commission_min)
        # Transfer fee: 万0.1 bilateral
        comm += notional * self.transfer_fee
        # Stamp tax: 万5 sell-only
        if not is_open:
            comm += notional * self.stamp_tax
        return comm

    def apply_slippage(self, price: float, direction: int) -> float:
        """A-share slippage (relatively small due to tick size)."""
        return price * (1 + direction * self.slippage_rate)


# ── Helpers ──


def _blocked_by_limit(
    engine,
    symbol: str,
    direction: int,
    bar: pd.Series,
    limit: float,
    position_direction: int | None = None,
) -> bool:
    """Whether a price-limit band blocks a fill on this bar.

    Shared by every engine with a daily band (A-share, India, China futures,
    global futures). The band comes from a base price the market knew before
    the order — ``pre_close``, else the prior bar's close — and is compared
    against the price the engine would actually fill at, which is this bar's
    open plus slippage.

    The earlier implementation derived the day's move from the CURRENT bar's
    close, which is lookahead and wrong in both directions: a name that opened
    locked but drifted back by the close was allowed to trade at the locked
    open, and a name that opened freely but closed limit-up was refused a fill
    it would have got.

    Args:
        engine: Engine instance (needs the BaseEngine band helpers).
        symbol: Symbol being traded.
        direction: 1 (buy / open long), -1 (sell short), 0 (close).
        bar: Current bar.
        limit: Band half-width as a fraction (0.1 for +/-10%).
        position_direction: For ``direction == 0``, the direction of the
            position being closed: 1 closes a long (a sell, blocked at the
            lower band), -1 closes a short (a buy, blocked at the upper band).
            Defaults to a long close, which is the cash-equity case.

    Returns:
        True when the band blocks the fill. False when it does not, and also
        when no historical base price is reachable — an unknown band must not
        fabricate a block.
    """
    band = engine.limit_band(symbol, bar, limit)
    if band is None:
        return False
    lower, upper = band
    # BaseEngine books a close with the OPPOSITE of the position's direction,
    # so slippage moves the price the other way. Checking the raw open here
    # would approve a fill that is then booked outside the band.
    fill_direction = -(position_direction or 1) if direction == 0 else direction
    fill = engine.prospective_fill_price(bar, fill_direction)
    if fill is None:
        return False

    # Relative tolerance: a fill within a rounding step of the band counts as
    # touching it, matching the old check's 0.1pp slack in percentage terms.
    tol = 1e-9 * max(abs(lower), abs(upper), 1.0)
    buying = direction == 1 or (direction == 0 and position_direction == -1)
    if buying:
        return fill >= upper - tol
    return fill <= lower + tol


def _new_listing_without_limit(
    state: BaseEngine, symbol: str, bar: pd.Series, day: date | None, limit: float
) -> bool:
    """Whether the bar belongs to a new listing's first sessions, which have no limit.

    Bars carry no listing date, and a series can also start late after a
    suspension. So the session must be among the first in the loaded bars, and
    its open must lie clearly outside the band, where an exchange that applied
    the limit would have rejected the orders. Unadjusted bars without pre_close
    can look the same when an ex-date falls in those first sessions.

    Args:
        state: Engine that owns the loaded bars and the previous closes.
        symbol: Stock code.
        bar: Current bar. Only its open is read, never the later prices.
        day: Trading date of the bar.
        limit: Band half-width as a fraction.

    Returns:
        True when the limit should not block this bar.
    """
    frame = (state._data_map or {}).get(symbol)
    band = state.limit_band(symbol, bar, limit + float(NO_LIMIT_MARGIN))
    if frame is None or band is None or band[0] <= float(bar["open"]) <= band[1]:
        return False
    sessions = pd.unique(frame.index.date)
    return day in sessions[:unrestricted_sessions(symbol, sessions[0])]


def _order_grid(symbol: str) -> tuple[int, int]:
    """Smallest buy order and its step, in shares, on the symbol's board.

    Args:
        symbol: Stock code (e.g. 600000.SH, 688001.SH, 830799.BJ).

    Returns:
        ``(minimum, step)``. The STAR Market (688xxx, 689xxx CDRs) takes at
        least 200 shares and the Beijing exchange at least 100, each then in
        1-share steps; the main board and ChiNext trade 100-share lots.
    """
    market_board = board(symbol)
    if market_board == "star":
        return 200, 1
    if market_board == "bse":
        return 100, 1
    return 100, 100


def china_a_can_execute(state, rules, symbol: str, direction: int, bar: pd.Series) -> bool:
    """A-share execution rules read against ``state`` with params from ``rules``.

    Composite runs pass the composite engine as ``state`` (it owns the shared
    positions and the close panel) and the A-share sub-engine as ``rules``;
    a single-market run passes the same engine for both. Reading through the
    state side is what lets the composite enforce T+1 and the limit bands
    instead of evaluating them against a stateless rule book (#1292).
    """
    # 1. No short selling
    if direction == -1:
        return False

    # 2. T+1: can't sell shares bought today
    bar_date = _bar_date(bar)
    if direction == 0:
        pos = state.positions.get(symbol)
        if pos is not None:
            entry_date = pos.entry_time.date() if hasattr(pos.entry_time, "date") else None
            if bar_date is not None and entry_date is not None and bar_date == entry_date:
                return False

    # 3. Price limits, tested at execution time (see _blocked_by_limit).
    limit = float(daily_limit(symbol, bar_date if pd.notna(bar_date) else None) or 0)
    if _blocked_by_limit(state, symbol, direction, bar, limit) and not _new_listing_without_limit(
        state, symbol, bar, bar_date, limit
    ):
        return False

    return True
