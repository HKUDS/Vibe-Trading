"""FX conversion for portfolio valuation.

Rates are expressed as currency units per USD. Currency identity and rate
availability are deliberately separate: a valid ISO currency may still be
unrateable by the current production FX feed, in which case valuation fails
closed with the missing currency named.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Mapping
from zoneinfo import ZoneInfo

from dateutil.easter import easter

from src.portfolio.compatibility import PortfolioContractError

Rates = Mapping[str, Decimal]
REFERENCE_SOURCE = "Frankfurter v1 reference rates"

DISPLAY_RATE_CURRENCIES = (
    "USD", "CNY", "HKD", "EUR", "GBP", "JPY", "SGD", "CAD", "AUD", "CHF", "NZD", "MYR", "KRW",
    "BRL", "CZK", "DKK", "HUF", "IDR", "ILS", "INR", "ISK", "MXN",
    "NOK", "PHP", "PLN", "RON", "SEK", "THB", "TRY", "ZAR",
)


def _publication_day(day: date) -> bool:
    # ECB TARGET closing days, not all German or ECB staff holidays.
    if day.weekday() >= 5 or (day.month, day.day) in {(1, 1), (5, 1), (12, 25), (12, 26)}:
        return False
    return (day - easter(day.year)).days not in (-2, 1)


def reference_current(as_of: str, fetched_at: str) -> bool:
    """Check a Frankfurter reference date at the time it was retrieved.

    Args:
        as_of: Reference day in ISO format.
        fetched_at: Timestamp with the retrieval offset.

    Returns:
        Whether the quote covers the last expected publication. Allow one
        hour after the usual 16:00 Frankfurt update for feed propagation.
    """
    try:
        stamp = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return False
        local = stamp.astimezone(ZoneInfo("Europe/Berlin"))
        day = date.fromisoformat(as_of)
        expected = local.date()
        if local.hour < 17:
            expected -= timedelta(days=1)
        while not _publication_day(expected):
            expected -= timedelta(days=1)
        return expected <= day <= local.date() and _publication_day(day)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return False


def _validated_rate(pair: str, value: Decimal) -> Decimal:
    """Return a finite positive FX rate or fail closed naming its pair."""
    rate = Decimal(value)
    if not rate.is_finite() or rate <= 0:
        raise PortfolioContractError(f"invalid FX rate for {pair}: {value}")
    return rate


def build_rates(usd_cny: Decimal, usd_hkd: Decimal) -> dict[str, Decimal]:
    """Build the legacy three-currency rates map, anchored on one USD."""
    return {
        "USD": Decimal("1"),
        "CNY": _validated_rate("USD/CNY", usd_cny),
        "HKD": _validated_rate("USD/HKD", usd_hkd),
    }


def to_usd(value: Decimal, currency: str, rates: Rates) -> Decimal:
    """Convert value into USD, failing closed when a rate is unavailable."""
    code = str(currency or "").upper()
    rate = rates.get(code)
    if rate is None:
        raise PortfolioContractError(
            f"portfolio FX conversion is not available for: {code}"
        )
    rate = _validated_rate(f"USD/{code}", rate)
    return value / rate


def from_usd(value_usd: Decimal, currency: str, rates: Rates) -> Decimal:
    """Convert a USD value into currency, failing closed on a rate gap."""
    code = str(currency or "").upper()
    rate = rates.get(code)
    if rate is None:
        raise PortfolioContractError(
            f"portfolio FX conversion is not available for: {code}"
        )
    rate = _validated_rate(f"USD/{code}", rate)
    return value_usd * rate


@dataclass(frozen=True)
class FxQuote:
    """One coherent reference-rate observation and its separate retrieval time."""

    rates: Rates
    fetched_at: str
    as_of: str | None = None
    source: str = "injected"

    def validated(self) -> FxQuote:
        """Reject a malformed USD base or a non-finite/non-positive rate."""
        rates = {code: _validated_rate(f"USD/{code}", value) for code, value in self.rates.items()}
        if rates.get("USD") != 1 or not {"CNY", "HKD"} <= rates.keys():
            raise PortfolioContractError("FX quote requires USD=1 and CNY/HKD rates")
        return FxQuote(rates, self.fetched_at, self.as_of, self.source)

    def to_dict(self) -> dict:
        """Serialize rates without losing decimal precision."""
        return {"rates": {k: str(v) for k, v in self.rates.items()},
                "fetched_at": self.fetched_at, "as_of": self.as_of, "source": self.source}
