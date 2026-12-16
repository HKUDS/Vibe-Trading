"""Pure execution decisions shared by snapshot and saved paper accounts."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from ..fees import money


@dataclass(frozen=True, slots=True)
class Execution:
    """Cash and position changes for an accepted fill, or a rejection with no changes."""

    cash: Decimal
    quantity: Decimal | int
    basis: Decimal
    fee: Decimal
    rejection: str | None = None


def price_rejection(side, price, limit=None, *, upper=None, lower=None):
    """Check exchange bands before a customer's limit at the execution price.

    Args:
        side: Buy or sell.
        price: Price in the instrument's tick convention.
        limit: Optional customer limit.
        upper: Inclusive upper exchange band.
        lower: Inclusive lower exchange band.

    Returns:
        The first blocking reason or None.
    """
    if side == "buy":
        if upper is not None and price >= upper:
            return "limit_up"
        if limit is not None and price > limit:
            return "limit_not_marketable"
    else:
        if lower is not None and price <= lower:
            return "limit_down"
        if limit is not None and price < limit:
            return "limit_not_marketable"
    return None


def position_rejection(side, qty, held, available):
    """Distinguish a shortfall from shares locked until the next session.

    Args:
        side: Buy or sell.
        qty: Shares to execute.
        held: Position before the trade.
        available: Sellable shares, including any settlement restrictions.

    Returns:
        The blocking reason or None.
    """
    if side == "sell":
        if qty > held:
            return "insufficient_position"
        if qty > available:
            return "t_plus_1"
    return None


def cash_after_fill(cash, side, qty, price, fee, *, round_notional=False):
    """Apply the ledger's per-fill rounding during both sizing and settlement.

    Args:
        cash: Opening cash balance.
        side: Buy or sell.
        qty: Filled units.
        price: Decimal unit price.
        fee: Total transaction charges.
        round_notional: Round consideration before computing the balance.

    Returns:
        Balance after this fill in minor currency units.
    """
    notional = qty * price
    if round_notional:
        notional = money(notional)
    return money(cash + (-notional if side == "buy" else notional) - fee)


def execute(side, qty, price, fee, *, cash, held, available, basis, spendable=None,
            round_notional=False, allow_sell_deficit=False, cash_first=False) -> Execution:
    """Decide one fill before either ledger mutates.

    Args:
        side: Buy or sell.
        qty: Actual shares after volume clipping.
        price: Matched Decimal price.
        fee: Total fee under the caller's schedule.
        cash: Balance in the order currency.
        held: Shares of the affected position.
        available: Sellable shares after settlement restrictions.
        basis: Current average cost excluding fees.
        spendable: Balance excluding reserved or unavailable currency.
        round_notional: Snapshot contracts round consideration before cash.
        allow_sell_deficit: Older all-or-none snapshots permit fee-only deficits.
        cash_first: Saved accounts report a cash shortfall before a position shortfall.

    Returns:
        A single decision for both the cash and position write.
    """
    if side not in ("buy", "sell"):
        raise ValueError("execution side must be buy or sell")
    if qty <= 0:
        raise ValueError("execution quantity must be positive")
    buying = side == "buy"
    balance = cash_after_fill(cash, side, qty, price, fee, round_notional=round_notional)
    rejection = position_rejection(side, qty, held, available)
    if (cash_first or rejection is None) and (
        (balance < 0 and (buying or not allow_sell_deficit))
        or (buying and spendable is not None and cash - balance > spendable)
    ):
        rejection = "insufficient_cash"
    if rejection:
        return Execution(cash, held, basis, Decimal(0), rejection)
    if buying:
        basis = ((held * basis + qty * price) / (held + qty)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    return Execution(balance, held + qty if buying else held - qty, basis, fee)
