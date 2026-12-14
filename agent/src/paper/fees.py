"""Historical fee schedules shared by admission, fills, and future replay."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import yaml

_CONFIG = yaml.safe_load(Path(__file__).with_name("fees.yaml").read_text(encoding="utf-8"))
_CENT = Decimal("0.01")
_ZERO = Decimal(0)


def decimal(value) -> Decimal:
    """Convert through text, preserving decimal price boundaries.

    Args:
        value: A finite number or numeric string.

    Returns:
        Exact decimal representation of the input text.

    Raises:
        ValueError: The value is nonfinite.
    """
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Paper amounts must be finite")
    return result


def money(value: Decimal) -> Decimal:
    """Round an amount to the minor unit shared by CNY, HKD, and USD."""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Fee:
    """Minor-unit total and underlying component amounts."""

    total: Decimal
    breakdown: dict[str, Decimal]


def schedule_defaults(schedule: str, market: str) -> dict:
    """Return the default fee parameters for a market.

    Args:
        schedule: Schedule identifier.
        market: Paper execution market.

    Returns:
        A copy of the configured fees.
    """
    return dict(_CONFIG["schedules"][schedule][market])


def snapshot(schedule: str, market: str, overrides: dict) -> dict:
    """Validate and capture the fee schedule and one market's overrides.

    Raises:
        ValueError: An override is unknown or negative.
    """
    baseline = schedule_defaults(schedule, market)
    values = {key: decimal(value) for key, value in overrides.items()}
    if values.keys() - baseline.keys() or any(value < 0 for value in values.values()):
        raise ValueError("Invalid paper fee override")
    return {"schedule": schedule, "overrides": {key: str(value) for key, value in values.items()}}


def calculate(params: dict, market: str, day: date, side: str,
              quantity: int, price: Decimal, *, is_etf: bool = False) -> Fee:
    """Calculate one execution using date-effective terms and the order snapshot.

    Args:
        params: Schedule and overrides captured by snapshot.
        market: Paper market key.
        day: Execution date in that market.
        side: Buy or sell.
        quantity: Number of shares.
        price: Decimal execution price.
        is_etf: Apply fund-specific statutory exemptions.

    Returns:
        Fee total in minor units and its component breakdown.
    """
    schedule = params["schedule"]
    resolved = dict(_CONFIG["schedules"][schedule][market])
    for period in _CONFIG["history"].get(market, ()):
        if period["from"] > day:
            break
        resolved.update({key: value for key, value in period.items() if key != "from"})
    resolved.update(params["overrides"])
    return _fee_components(resolved, market, side, quantity, price, is_etf=is_etf,
                           whole_stamp=schedule == "legacy_v1")


def _fee_components(resolved, market, side, quantity, price, *, is_etf=False,
                    whole_stamp=False, sec_on_buy=False) -> Fee:
    """Price a fill using already resolved terms, independent of ledger storage."""
    notional = quantity * price

    def rate(key):
        return decimal(resolved.get(key, "0"))

    if market == "cn_a":
        components = {
            "commission": max(rate("commission_min"), notional * rate("commission_rate")),
            "stamp_tax": notional * rate("stamp_tax")
            if not is_etf and (side == "sell" or resolved.get("stamp_on_buy", False)) else _ZERO,
            "transfer_fee": _ZERO if is_etf else notional * rate("transfer_fee"),
        }
    elif market == "hk":
        stamp = _ZERO if is_etf and resolved.get("etf_stamp_exempt") else notional * rate("hk_stamp_tax")
        if whole_stamp:
            stamp = stamp.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        components = {
            "commission": max(rate("commission_min"), notional * rate("hk_commission")),
            "stamp_tax": stamp,
            "levy": notional * rate("hk_levy"),
            "settlement": notional * rate("hk_settlement"),
        }
    else:
        components = {
            "commission": max(rate("commission_min"), quantity * rate("commission_per_share")),
            "sec_fee": notional * rate("sec_fee_rate") if side == "sell" or sec_on_buy else _ZERO,
        }
    return Fee(money(sum(components.values(), _ZERO)), components)
