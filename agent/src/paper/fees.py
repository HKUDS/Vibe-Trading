"""Historical fee schedules shared by admission, fills, and future replay."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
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


def effective_terms(params: dict, market: str, day: date) -> dict:
    """Resolve the order snapshot and date-effective rates before fill-specific exemptions."""
    schedule = params["schedule"]
    resolved = schedule_defaults(schedule, market)
    for period in _CONFIG["history"].get(market, ()):
        if period["from"] > day:
            break
        resolved.update({key: value for key, value in period.items() if key != "from"})
    resolved.update(params["overrides"])
    if market == "us" and "us_terms" in params:
        resolved.update(params["us_terms"])
    if market == "hk" and params.get("hk_exchange"):
        terms = next((row for row in reversed(_CONFIG["hk_exchange"]) if row["from"] <= day), None)
        if not terms:
            raise ValueError("Missing exchange fee history for this Hong Kong trade")
        resolved["hk_exchange"] = terms
    return resolved


def calculate(params: dict, market: str, day: date, side: str,
              quantity: int | Decimal, price: Decimal, *, is_etf: bool = False,
              order_notional: Decimal | None = None) -> Fee:
    """Calculate one execution using date-effective terms and the order snapshot.

    Args:
        params: Schedule and overrides captured by snapshot.
        market: Paper market key.
        day: Execution date in that market.
        side: Buy or sell.
        quantity: Number of shares.
        price: Decimal execution price.
        is_etf: Apply fund-specific statutory exemptions.
        order_notional: Exact price times quantity summed over a split order.

    Returns:
        Fee total in minor units and its component breakdown.
    """
    schedule = params["schedule"]
    resolved = effective_terms(params, market, day)
    fee = _fee_components(resolved, market, side, quantity, price, is_etf=is_etf,
                          whole_stamp=schedule == "legacy_v1", order_notional=order_notional)
    multiplier = decimal(params.get("execution_cost_multiplier", 1))
    if multiplier == 1:
        return fee
    scaled = {key: amount * multiplier for key, amount in fee.breakdown.items()}
    return Fee(money(sum(scaled.values(), _ZERO)), scaled)


def _fee_components(resolved, market, side, quantity, price, *, is_etf=False,
                    whole_stamp=False, sec_on_buy=False, order_notional=None) -> Fee:
    """Price a fill using already resolved terms, independent of ledger storage."""
    notional = quantity * price if order_notional is None else order_notional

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
        if terms := resolved.get("hk_exchange"):
            components["stamp_tax"] = stamp.quantize(Decimal(1), rounding=ROUND_CEILING)
            components["commission"] = money(components["commission"])
            del components["levy"]
            for name in ("trading", "sfc", "afrc", "settlement"):
                components[name] = money(notional * decimal(terms[name]))
            if "minimum" in terms:
                components["settlement"] = min(decimal(terms["maximum"]), max(
                    decimal(terms["minimum"]), components["settlement"]
                ))
    else:
        components = {
            "commission": max(rate("commission_min"), quantity * rate("commission_per_share")),
            "sec_fee": notional * rate("sec_fee_rate") if side == "sell" or sec_on_buy else _ZERO,
        }
        if resolved.get("sec_rounding") == "ceil_cent":
            components["sec_fee"] = components["sec_fee"].quantize(_CENT, rounding=ROUND_CEILING)
        if "commission_cap_rate" in resolved:
            components["commission"] = min(components["commission"], notional * rate("commission_cap_rate"))
        if "taf_per_share" in resolved:
            components["taf"] = (
                min(quantity * rate("taf_per_share"), rate("taf_cap"))
                if side == "sell" and price >= rate("taf_per_share") else _ZERO
            )
    return Fee(money(sum(components.values(), _ZERO)), components)
