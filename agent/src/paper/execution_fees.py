"""US equity commission terms shared by minute and depth execution."""

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator

from .fees import Fee, calculate

_Rate = Annotated[Decimal, Field(ge=0, le=10000, decimal_places=12), PlainSerializer(str)]
_Weight = Annotated[Decimal, Field(ge=0, le=1, decimal_places=16), PlainSerializer(str)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class _Tier(_Input):
    after: int = Field(strict=True, ge=1, le=10**12)
    per_share: _Rate


class _Terms(_Input):
    effective: Annotated[date, PlainSerializer(lambda d: d.isoformat())]
    commission_per_share: _Rate
    commission_min: _Rate = Decimal(0)
    commission_cap_rate: _Weight | None = None
    sec_fee_rate: _Weight = Decimal(0)
    sec_rounding: Literal["aggregate", "ceil_cent"] = "aggregate"
    taf_per_share: _Rate = Decimal(0)
    taf_cap: _Rate = Decimal(0)
    tiers: list[_Tier] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _ordered(self):
        if bool(self.taf_per_share) != bool(self.taf_cap):
            raise ValueError("Supply both TAF rate and cap")
        if any(a.after >= b.after for a, b in zip(self.tiers, self.tiers[1:])):
            raise ValueError("Use increasing monthly volume thresholds")
        return self

    def _params(self, volume):
        """Choose the order's tier using only previously executed shares."""
        terms = self.model_dump(exclude={"effective", "tiers"}, exclude_none=True)
        for tier in self.tiers:
            if volume < tier.after:
                break
            terms["commission_per_share"] = str(tier.per_share)
        return {"schedule": "engine", "overrides": {}, "us_terms": terms}


class _TapeTerms(_Terms):
    """Exchange-specific terms for tapes with observed routes."""

    clearing_per_share: _Rate = Decimal(0)
    pass_through_rate: _Weight = Decimal(0)
    venue_per_share: dict[
        Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,24}$")],
        Annotated[Decimal, Field(ge=-1, le=1, decimal_places=12), PlainSerializer(str)],
    ] = Field(default_factory=dict, max_length=100)
    fee_decimals: int = Field(default=2, strict=True, ge=2, le=8)


_NEW_YORK = ZoneInfo("America/New_York")


def _trading_day(ns):
    return datetime.fromtimestamp(ns // 10**9, _NEW_YORK).date()


class OrderFees:
    """Apply one commission minimum to all executions of the current order."""

    def __init__(self, periods, shares, first):
        self.periods = periods
        self.month = _trading_day(first).replace(day=1)
        self.volume = shares

    def prepare(self, at, side, size, gross, venue):
        """Quote the complete sweep before admission, without counting unfilled shares.

        Args:
            at: Snapshot timestamp in nanoseconds.
            side: Buy or sell.
            size: Executable quantity.
            gross: Principal at the reserved price.
            venue: Declared route for this order, if present.

        Returns:
            Projected total charge for the order.
        """
        self.day = _trading_day(at)
        month = self.day.replace(day=1)
        if month != self.month:
            self.month, self.volume = month, 0
        period = next(p for p in reversed(self.periods) if p.effective <= self.day)
        self.params = period._params(self.volume)
        self.terms = period
        if period.venue_per_share and venue not in period.venue_per_share:
            raise ValueError("Provide a per-share rate for each routed venue in this fee period")
        self.venue_rate = period.venue_per_share.get(venue, Decimal(0))
        self.unit = Decimal(1).scaleb(-period.fee_decimals)
        self.side = side
        self.size = 0
        self.gross = self.charged = Decimal(0)
        self.period = period.effective
        return self._fee(size, gross, reserve=True).total

    def _fee(self, size, gross, *, reserve=False):
        base = calculate(self.params, "us", self.day, self.side, size, gross / size, order_notional=gross)
        parts = base.breakdown.copy()
        terms = self.terms
        if terms.clearing_per_share:
            parts["clearing"] = size * terms.clearing_per_share
        if terms.pass_through_rate:
            parts["pass_through"] = parts["commission"] * terms.pass_through_rate
        if self.venue_rate:
            # A rebate cannot fund a purchase before execution.
            parts["venue"] = size * (max(0, self.venue_rate) if reserve else self.venue_rate)
        total = sum(parts.values()).quantize(self.unit, rounding=ROUND_HALF_UP)
        return Fee(total, parts)

    def fill(self, size, price):
        """Accrue the difference between successive rounded order totals.

        Args:
            size: Matched shares on this execution.
            price: Exact execution price.

        Returns:
            Incremental charge in dollars.
        """
        self.size += size
        self.gross += price * size
        self.volume += size
        fee = self._fee(self.size, self.gross)
        change = fee.total - self.charged
        self.charged = fee.total
        self.components = fee.breakdown
        return change
