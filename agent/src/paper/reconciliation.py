"""Compare a simulated journal with independently supplied execution records."""

from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator

_Symbol = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
_Time = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
_Amount = Annotated[Decimal, Field(max_digits=28, decimal_places=12), PlainSerializer(str, return_type=str)]
_Count = Annotated[int, Field(strict=True, ge=0, le=10**10)]
_Signed = Annotated[int, Field(strict=True, ge=-(10**12), le=10**12)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


_Venue = Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,24}$")]
_Reference = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:/-]{1,128}$")]


class _Posting(_Record):
    venue: _Venue | None = None
    currency: Literal["USD", "HKD"] | None = None
    symbol: _Symbol
    at: _Time
    quantity: _Signed
    price: _Amount = Field(ge=0)
    fee: _Amount | None = None

    @model_validator(mode="after")
    def _nonzero(self):
        if not self.quantity:
            raise ValueError("Use signed nonzero quantities for fills")
        return self


class _Fill(_Posting):
    price: _Amount = Field(gt=0)
    order_id: _Reference | None = None
    execution_id: _Reference | None = None


class _Order(_Record):
    order_id: _Reference | None = None
    venue: _Venue | None = None
    sent_at: _Time | None = None
    arrived_at: _Time | None = None
    symbol: _Symbol
    at: _Time
    requested: _Signed
    submitted: _Count
    filled: _Count
    rejected: str | None = Field(default=None, min_length=1, max_length=120)
    cancelled_at: _Time | None = None
    cancelled: _Count | None = None
    reason: Literal["margin_liquidation"] | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if (
            (self.sent_at is not None and int(self.sent_at) > int(self.at))
            or (self.arrived_at is not None and not int(self.sent_at or 0) <= int(self.arrived_at) <= int(self.at))
            or not self.requested
            or self.submitted > abs(self.requested)
            or self.filled > self.submitted
            or (self.cancelled is None) != (self.cancelled_at is None)
            or self.cancelled_at
            and (int(self.cancelled_at) < int(self.at) or self.filled + self.cancelled != self.submitted)
        ):
            raise ValueError("Inconsistent broker order quantities or cancellation")
        return self


class _Settlement(_Record):
    symbol: _Symbol
    day: Annotated[date, PlainSerializer(str, return_type=str)]
    status: Literal["assignment", "exercise", "expired", "flat"]
    contracts: _Signed
    delivered: _Signed | None = None
    delivery: Literal["physical", "cash"] | None = None
    legs: list[_Posting] | None = Field(default=None, max_length=100)


def _validate_links(orders, fills):
    """Check broker-local identities before comparing the economic events."""
    for rows, field in ((orders, "order_id"), (fills, "execution_id"), (fills, "order_id")):
        if rows:
            ids = [getattr(row, field) for row in rows]
            if any(ids) and not all(ids):
                raise ValueError(f"Supply {field} throughout its journal or omit it")
            if ids[0] and (rows is orders or field == "execution_id") and len(set(ids)) != len(ids):
                raise ValueError(f"Duplicate broker {field}")
    if orders is None or fills is None:
        return
    if not ((orders and orders[0].order_id) or (fills and fills[0].order_id)):
        return
    by_id = {order.order_id: order for order in orders}
    totals = Counter()
    for fill in fills:
        order = by_id.get(fill.order_id)
        if not order or not fill.order_id:
            raise ValueError("Unlinked broker execution")
        if (order.symbol != fill.symbol or order.requested * fill.quantity < 0
                or int(fill.at) < int(order.arrived_at or order.sent_at or order.at)
                or (order.cancelled_at and int(fill.at) > int(order.cancelled_at))):
            raise ValueError("Broker execution conflicts with linked order")
        totals[fill.order_id] += abs(fill.quantity)
    if any(totals[o.order_id] != o.filled for o in orders):
        raise ValueError("Broker execution quantities disagree with linked order")


class BrokerReference(_Record):
    """Redacted, closed-window records. Omission is different from an empty journal."""

    currency: Literal["USD"]
    fills: list[_Fill] | None = Field(default=None, max_length=100000)
    orders: list[_Order] | None = Field(default=None, max_length=50000)
    position: _Signed | None = None
    balance: _Amount | None = None
    settlement: _Settlement | None = None
    liquidation_pending: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def _evidence(self):
        if self.fills is None and self.orders is None and self.settlement is None:
            raise ValueError("Supply fills, orders or a settlement statement")
        for fills in (self.fills, self.settlement and self.settlement.legs):
            if fills and len({row.fee is None for row in fills}) > 1:
                raise ValueError("Provide fees for every fill in a journal or omit all fees")
        _validate_links(self.orders, self.fills)
        return self


class _Conversion(_Record):
    at: _Time
    usd: _Amount
    hkd: _Amount
    rate: _Amount = Field(gt=0)


class _Sale(_Record):
    at: _Time
    currency: Literal["USD", "HKD"]
    amount: _Amount = Field(gt=0)


class _Receivable(_Record):
    symbol: _Symbol
    market: Literal["us", "hk"]
    currency: Literal["USD", "HKD"]
    ex_date: Annotated[date, PlainSerializer(str)]
    amount: _Amount
    pay_date: Annotated[date, PlainSerializer(str)] | None


class BasketReference(_Record):
    """Complete symbol quantities include flat positions. Missing fields stay unchecked."""

    currency: Literal["USD"]
    fills: list[_Fill] | None = Field(default=None, max_length=100000)
    orders: list[_Order] | None = Field(default=None, max_length=100000)
    positions: dict[_Symbol, _Signed] | None = None
    conversions: list[_Conversion] | None = Field(default=None, max_length=100000)
    pending_sales: list[_Sale] | None = Field(default=None, max_length=100000)
    receivables: list[_Receivable] | None = Field(default=None, max_length=100000)
    balance: _Amount | None = None

    @model_validator(mode="after")
    def _evidence(self):
        if self.fills is None and self.orders is None:
            raise ValueError("Supply a broker fill or order journal")
        if self.fills and len({row.fee is None for row in self.fills}) > 1:
            raise ValueError("Provide fees for every fill in a journal or omit all fees")
        _validate_links(self.orders, self.fills)
        return self


def reconcile(request, journal):
    """Reconcile only observed fields without feeding evidence into the simulator.

    Args:
        request: Execution request with a validated broker reference.
        journal: Simulated journal after any rolls and delivery.

    Returns:
        Coverage and bounded differences, retaining same-time fill multiplicity.
    """
    ref = request.broker
    checked, missing, differences = [], [], {}
    diagnostics = {}

    def compare(key, expected, actual):
        if expected is None:
            missing.append(key)
            return
        checked.append(key)
        if expected != actual:
            differences[key] = dict(broker=expected, simulation=actual)

    def events(key, expected, actual, model):
        if expected is None:
            missing.append(key)
            return
        # External identifiers have no simulated counterparts. The reference
        # validator checks their uniqueness and order-to-fill relationship.
        fields = [k for k in model.model_fields if k not in ("execution_id", "order_id")]
        for name in ("venue", "sent_at", "arrived_at", "currency"):
            if name not in fields:
                continue
            supplied = [getattr(row, name) is not None for row in expected]
            if any(supplied) and not all(supplied):
                raise ValueError(f"Supply {name} on every {key} row or omit it throughout")
            if not any(supplied):
                fields.remove(name)
                if any(name in row for row in actual):
                    missing.append(key + "." + name)
        if issubclass(model, _Posting) and expected and expected[0].fee is None:
            fields.remove("fee")
            missing.append(key + ".fee")
        checked.append(key)

        def signature(row):
            values = []
            for field in fields:
                value = row.get(field, getattr(request, "symbol", None) if field == "symbol" else None)
                if field == "currency" and "currency" not in row:
                    value = "USD"
                values.append(
                    Decimal(str(value)) if field in ("price", "fee", "amount", "usd", "hkd", "rate") else value
                )
            return tuple(values)

        def first(counter):
            if counter:
                return {
                    k: str(v) if isinstance(v, Decimal) else v for k, v in zip(fields, next(iter(counter)), strict=True)
                }

        broker = Counter(signature(row.model_dump()) for row in expected)
        simulation = Counter(signature(row) for row in actual)
        if broker != simulation:
            absent, extra = broker - simulation, simulation - broker
            differences[key] = dict(
                broker_only=absent.total(), simulation_only=extra.total(), broker=first(absent), simulation=first(extra)
            )

            if key == "fills":
                # Compare the complete unmatched multisets. Identical totals
                # alone can hide a different allocation of partial fills.
                def projected(counter, keep):
                    counts = Counter()
                    for row, count in counter.items():
                        counts[tuple(row[i] for i in keep)] += count
                    return counts

                def unmatched(omit):
                    keep = [i for i, name in enumerate(fields) if name not in omit]
                    paired = projected(absent, keep) & projected(extra, keep)
                    return dict(broker_only=absent.total() - paired.total(),
                                simulation_only=extra.total() - paired.total())

                diagnostics["fill_diagnostics"] = dict(
                    compared_fields=fields,
                    excluding_time=unmatched({"at"}),
                    excluding_time_and_venue=unmatched({"at", "venue"}),
                    excluding_time_venue_and_price=unmatched({"at", "venue", "price"}),
                )

    events("fills", ref.fills, journal["fills"], _Fill)
    events("orders", ref.orders, journal["orders"], _Order)
    if ref.fills and ref.fills[0].execution_id:
        checked.append("fills.execution_id_unique")
    if ref.orders and ref.orders[0].order_id:
        checked.append("orders.order_id_unique")
        if ref.fills is not None:
            checked.append("orders.fill_links")
    basket = isinstance(ref, BasketReference)
    if basket:
        compare("positions", ref.positions, journal["positions"])
        for key, model in (("conversions", _Conversion), ("receivables", _Receivable), ("pending_sales", _Sale)):
            supplied = getattr(ref, key)
            if key in journal or supplied is not None:
                events(key, supplied, journal.get(key, []), model)
    else:
        compare("position", ref.position, journal["position"])
    compare("balance", ref.balance, Decimal(journal["balance"]))
    if not basket and request.kind != "equity":
        compare("liquidation_pending", ref.liquidation_pending, journal.get("liquidation_pending", False))
    elif not basket and ref.liquidation_pending is not None:
        compare("liquidation_pending", ref.liquidation_pending, False)
    if not basket and ref.settlement is not None:
        actual = journal.get("settlement", {})
        day = None
        if actual:
            day = (
                datetime.fromtimestamp(request.expiration // 10**9, timezone.utc)
                .astimezone(ZoneInfo("America/New_York"))
                .date()
                .isoformat()
            )
        compare("settlement.symbol", ref.settlement.symbol, request.symbol)
        compare("settlement.day", str(ref.settlement.day), day)
        for field in ("status", "contracts", "delivered", "delivery"):
            compare("settlement." + field, getattr(ref.settlement, field), actual.get(field))
        events("settlement.legs", ref.settlement.legs, actual.get("legs", []), _Posting)
    elif not basket and request.settlement:
        missing.append("settlement")
    if "balance" in differences:
        differences["balance"] = {k: str(v) for k, v in differences["balance"].items()}
    return dict(
        status="mismatch" if differences else "partial" if missing else "matched",
        checked=checked,
        unchecked=missing,
        differences=differences,
        **diagnostics,
    )
