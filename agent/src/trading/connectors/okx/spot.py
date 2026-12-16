"""OKX spot-only wallet validation shared by Portfolio and pre-trade checks."""

from decimal import Decimal, DecimalException
from typing import Any


FUNDING_CURRENCIES = frozenset({"USD", "USDT", "USDC"})


def spot_pair(symbol: str) -> tuple[str, str]:
    """Validate an exact pair supported by the USD exposure check.

    Args:
        symbol: Uppercase OKX instrument ID.

    Returns:
        Base and quote currencies.

    Raises:
        ValueError: The pair has no supported spot valuation.
    """
    base, _, quote = symbol.partition("-")
    if (not base.isascii() or not base.isalnum() or base != base.upper()
            or base in FUNDING_CURRENCIES or quote not in FUNDING_CURRENCIES):
        raise ValueError("Choose a spot pair such as BTC-USDT with a USD, USDT or USDC quote.")
    return base, quote


def spot_wallet(account: dict[str, Any]) -> dict[str, tuple[Decimal, Decimal]]:
    """Reconcile each currency's equity with the USD account total.

    Args:
        account: Normalized OKX balance with the currency detail list.

    Returns:
        Nonempty balances indexed by currency, with native units and USD value.

    Raises:
        ValueError: Currency identity, USD conversion or total is uncertain.
    """
    wallet = {}
    try:
        details = account["details"]
        if not isinstance(details, list):
            raise ValueError
        for row in details:
            currency = row["currency"]
            units, usd = Decimal(str(row["equity"])), Decimal(str(row["equity_usd"]))
            if (not isinstance(currency, str) or not currency.isascii() or not currency.isalnum()
                    or currency != currency.upper() or currency in wallet
                    or not units.is_finite() or not usd.is_finite() or units < 0 or usd < 0
                    or bool(units) != bool(usd)):
                raise ValueError
            wallet[currency] = units, usd
        total = sum((usd for _, usd in wallet.values()), Decimal(0))
        equity = Decimal(str(account["total_equity"]))
        if (not equity.is_finite() or equity < 0 or bool(equity) != bool(total)
                or abs(total - equity) > Decimal("0.01")):
            raise ValueError
    except (KeyError, TypeError, ValueError, DecimalException):
        raise ValueError("Check OKX currency balances and USD equity. Refresh the spot account.") from None
    return {currency: pair for currency, pair in wallet.items() if pair[0]}
