"""Pure daily-bar execution rules and order-size validation."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

from backtest.engines.china_a import _order_grid
import yaml

from .calendar import session
from .fees import decimal
from .matching.execution import price_rejection
from .prices import Bar, Instrument

_CONFIG = yaml.safe_load(Path(__file__).with_name("price_limits.yaml").read_text(encoding="utf-8"))
RULES_VERSION = _CONFIG["version"]
HK_DEFAULT_LOT = 100
HK_ETP_BANDS = tuple((upper, Decimal(step)) for upper, step in _CONFIG["hk_etp"])


HK_STOCK_TABLE = _CONFIG["hk_stock"]


@lru_cache(maxsize=64)
def _hk_stock_bands(day):
    steps = dict(HK_STOCK_TABLE["bands"])
    for effective, changes in sorted(HK_STOCK_TABLE["changes"].items()):
        if day >= effective:
            steps.update(changes)
    return tuple((Decimal(upper), Decimal(step)) for upper, step in steps.items())


@dataclass(frozen=True)
class Decision:
    """One execution price or a stable reason why the order did not fill."""

    price: Decimal | None = None
    reason: str | None = None
    intraday_touch: bool = False


def price_tick(instrument: Instrument) -> Decimal | None:
    """Return the fixed minimum increment where the rules specify one."""
    if instrument.market == "cn_a":
        return decimal(_CONFIG["ticks"]["cn_etf" if instrument.is_etf else "cn_stock"])
    return None


def size_allowed(instrument: Instrument, side: str, qty: int, held: int,
                 hk_lot: int = HK_DEFAULT_LOT) -> bool:
    """Check exchange board lots and the full-position/odd-lot sale exceptions."""
    if type(qty) is not int or not 0 < qty <= 2**63 - 1:
        return False
    if instrument.market == "cn_a":
        minimum, step = _order_grid(instrument.symbol)
    elif instrument.market == "hk":
        minimum = step = hk_lot
    else:
        minimum = step = 1
    if side == "sell" and (qty == held or qty == held % step):
        return True
    return qty >= minimum and qty % step == 0


def _board(instrument):
    code = instrument.symbol.split(".")[0]
    if instrument.is_etf:
        if code.startswith("588"):
            return "star_etf"
        return "chinext_etf" if code in _CONFIG["chinext_etfs"] else "etf"
    if code.startswith(("688", "689")):
        return "star"
    return "chinext" if code.startswith(("300", "301")) else "main"


def _segment(board, day):
    return next((period for period in reversed(_CONFIG["boards"][board]) if day >= period["from"]), None)


def _ipo_exempt(instrument, day, board):
    listing = instrument.listing_date
    if not listing or day < listing or instrument.is_etf:
        return False
    key = f"main_{instrument.symbol[-2:].lower()}" if board == "main" else board
    regime = next((period for period in reversed(_CONFIG["ipo"][key]) if listing >= period["from"]), {})
    unbounded = regime.get("unrestricted_sessions", 0)
    if not unbounded:
        return False
    # Count scheduled sessions independently of bar availability.
    count = 0
    while listing <= day and count <= unbounded:
        count += session(instrument.market, listing) is not None
        listing += timedelta(days=1)
    return count <= unbounded


def _candidate(side, phase, limit, bar):
    price = bar.open if phase == "open" else bar.close
    if limit is None:
        return price
    if price_rejection(side, price, limit) is None:
        return price
    if phase == "open" and (bar.low <= limit if side == "buy" else bar.high >= limit):
        return limit
    return None


def decide(instrument: Instrument, side: str, phase: str, limit: Decimal | None, bar: Bar,
           previous: Bar | None, *, reference_close: Decimal | None = None) -> Decision:
    """Decide a cash equity fill without reading any later bar.

    Args:
        instrument: Security definition.
        side: Buy or sell.
        phase: Open (full bar for limits) or close (close price only).
        limit: Limit price, or None for market.
        bar: The execution day's settled, raw daily bar.
        previous: Most recent earlier raw bar.
        reference_close: Optional prior close adjusted for a corporate action.

    Returns:
        Executable price or failure reason. Missing required previous price is retryable.
    """
    if not decimal(bar.volume).is_finite() or bar.volume <= 0:
        return Decision(reason="suspended")
    price = _candidate(side, phase, limit, bar)
    if instrument.market == "cn_a":
        board = _board(instrument)
        period = _segment(board, bar.day)
        first_day = instrument.listing_date == bar.day
        if instrument.listing_date is not None and bar.day < instrument.listing_date:
            return Decision(reason="no_data")
        if not _ipo_exempt(instrument, bar.day, board):
            if first_day and side == "buy":
                return Decision(reason="limit_up")
            if not first_day and period:
                close = reference_close if reference_close is not None else previous.close if previous else None
                if close is None:
                    return Decision(reason="not_ready")
                tick = price_tick(instrument)
                close = close.quantize(tick, rounding=ROUND_HALF_UP)
                width = decimal(period["band"])
                compared = price if price is not None else bar.open if phase == "open" else bar.close
                upper = (close * (1 + width)).quantize(tick, rounding=ROUND_HALF_UP)
                lower = (close * (1 - width)).quantize(tick, rounding=ROUND_HALF_UP)
                reason = price_rejection(side, compared, upper=upper, lower=lower)
                if reason:
                    return Decision(reason=reason)
    if price is None:
        return Decision(reason="limit_not_reached")
    return Decision(price=price, intraday_touch=phase == "open" and price != bar.open)
