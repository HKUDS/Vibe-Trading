"""Local evidence only. No connector calls, retries or runtime state updates."""

from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, Field, model_validator

from .review_market import Currency, Evidence, Fraction, Money, Price, Text, identity
from .review_basket_relative import BasketPin


def _quota(account, now):
    from src.live.daily_count import DailyCountError, _read_counter
    from src.live.halt import halt_flag_set
    from src.live.mandate.model import MANDATE_SCHEMA_VERSION, consent_current
    from src.live.mandate.store import load_mandate
    from .store import _login_key

    broker = account["broker"]
    if (
        account.get("environment") != "live"
        or broker not in {"alpaca", "tiger", "futu", "mt5", "okx", "binance", "etoro"}
        or not account.get("binding_key")
        or not account.get("observed_account_key")
    ):
        return dict(reason="scope_unverified")
    mandate = load_mandate(broker)
    if not mandate or mandate.schema_version != MANDATE_SCHEMA_VERSION:
        return dict(reason="no_mandate")
    if (
        mandate.consent.broker != broker
        or _login_key(account["binding_key"], mandate.consent.account_ref) != account["observed_account_key"]
    ):
        return dict(reason="account_mismatch")
    if not consent_current(mandate.consent, now):
        return dict(reason="expired")
    cap = mandate.hard_caps.max_trades_per_day
    today = now.date().isoformat()
    try:
        day, used, _ = _read_counter(broker, today)
    except DailyCountError:
        day = None
    if day != today:
        return dict(limit=cap, reason="usage_unknown")
    return dict(
        limit=cap,
        used=used,
        remaining=max(0, cap - used),
        utc_day=today,
        reason="halted" if halt_flag_set(broker) else "max_trades_per_day" if used >= cap else None,
    )


def capabilities(snapshot):
    """Read the selected capture and only account-matched broker UTC counters."""
    from src.trading.profiles import list_profiles

    rows = []
    profiles = list_profiles()
    now = datetime.now(UTC)
    for i, account in enumerate(snapshot["accounts"], 1):
        profile = next(
            (
                p
                for p in profiles
                if p.id == account.get("profile_id")
                and p.connector == account["broker"]
                and p.environment == account.get("environment")
            ),
            None,
        )
        ok = bool(profile and account["status"] == "ok" and account.get("last_success_at"))
        scope = dict(reason="unverified")
        if ok and snapshot["snapshot_id"] != "sample":
            scope = _quota(account, now)
        if profile and profile.readonly:
            scope["readonly"] = True
        rows.append(
            dict(
                account=f"account_{i}",
                profile=profile.id if profile else None,
                broker=account["broker"],
                read_origin=account.get("read_origin"),
                status=account.get("status"),
                environment=account.get("environment"),
                declared=sorted(profile.capabilities) if profile else [],
                checked=account.get("last_success_at") if ok else None,
                observed=["account", "positions"] if ok else [],
                write_verified=False,
                **scope,
            )
        )
    return rows


class Event(Evidence):
    key: Text
    symbol: Text
    stage: Literal["signal", "target", "order", "fill", "nav"]
    at: AwareDatetime | None = Field(
        None, description="Observed event timestamp. Leave null for a date-only receipt, even for close orders."
    )
    signal: bool | None = Field(None, strict=True)
    weight: Fraction | None = None
    order: Text | None = None
    status: Text | None = None
    side: Literal["buy", "sell"] | None = None
    quantity: Price | None = None
    price: Price | None = None
    fee: Money | None = None
    nav: Money | None = None


class Stream(Evidence):
    source: Literal["broker", "paper", "backtest"]
    version: Text
    capital: Price
    timezone: Text
    currency: Currency
    events: list[Event] = Field(max_length=2000)


class Resting(Evidence):
    client_order_id: Text | None = None
    order_id: Text | None = None
    status: Text


class Restart(Evidence):
    account: Text
    environment: Literal["live", "paper"]
    observed_account: Text
    observed_environment: Literal["live", "paper"]
    recorded_at: AwareDatetime
    observed_at: AwareDatetime
    recorded: list[Resting]
    open_orders: list[Resting]
    positions: dict[Text, Money]
    observed_positions: dict[Text, Money]


class Replay(Evidence):
    use_import: bool = Field(False, strict=True)
    expected: Stream | None = None
    actual: Stream | None = None
    restart: Restart | None = None
    basket: BasketPin | None = None
    reference: BasketPin | None = None
    restart_from: BasketPin | None = None

    @model_validator(mode="after")
    def one_source(self):
        if self.basket:
            if self.expected or self.actual or self.restart or self.use_import:
                raise ValueError("Select the original basket alone, without replacement execution evidence.")
            if self.restart_from and not self.reference:
                raise ValueError("Select an independent reference before checking a continued basket prefix.")
        elif self.reference or self.restart_from:
            raise ValueError("Basket reference and restart_from require the owning basket.")
        elif self.expected is None or self.actual is None:
            raise ValueError("Provide both execution streams, or select their original project basket.")
        return self


def recovery(record):
    """Use the runtime's pure diff functions, skipping all persistence."""
    from src.live.runtime.reconcile import _diff_orders, _diff_positions, _order_identity

    if (
        record.account != record.observed_account
        or record.environment != record.observed_environment
        or record.observed_at < record.recorded_at
    ):
        return ["scope_mismatch"]
    before, after = ([r.model_dump() for r in group] for group in (record.recorded, record.open_orders))
    for group in (before, after):
        ids = [_order_identity(row) for row in group]
        if not all(ids) or len(set(ids)) != len(ids):
            return ["unknown_order"]
    old, new = (
        [dict(symbol=s, qty=q) for s, q in book.items()] for book in (record.positions, record.observed_positions)
    )
    kinds = [d.kind for d in _diff_orders(before, after) + _diff_positions(old, new)]
    if any(_order_identity(row) not in {_order_identity(r) for r in before} for row in after):
        kinds.append("untracked_order")
    return kinds


_FIELDS = {
    "signal": ("signal",),
    "target": ("weight",),
    "order": ("status", "side", "quantity"),
    "fill": ("side", "quantity", "price", "fee"),
    "nav": ("nav",),
}


def replay(case):
    """Align user-assigned event keys within a common strategy and clock."""
    left, right = case.expected, case.actual
    conflicts = [k for k in ("version", "capital", "currency", "timezone") if getattr(left, k) != getattr(right, k)]
    try:
        zone = ZoneInfo(left.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        conflicts.append("timezone")
    recovery_rows = recovery(case.restart) if case.restart else []
    result = dict(
        conflicts=conflicts,
        recovery=recovery_rows,
        first=None,
        rows=[],
        resend=False,
        expected=left.source,
        actual=right.source,
        version=left.version,
        currency=left.currency,
        timezone=left.timezone,
        capital=left.capital,
    )
    if conflicts:
        return result

    def index(stream):
        data = {}
        for e in stream.events:
            key = (e.key, e.stage)
            if key in data:
                raise ValueError("duplicate_event")
            data[key] = e
        return data

    expected, actual = index(left), index(right)

    def sort_key(key):
        a, b = expected.get(key), actual.get(key)
        stamps = [v.at for v in (a, b) if v and v.at]
        return (min(stamps) if stamps else datetime.max.replace(tzinfo=UTC), list(_FIELDS).index(key[1]), key[0])

    for key in sorted(expected.keys() | actual.keys(), key=sort_key):
        a, b = expected.get(key), actual.get(key)
        stage = key[1]
        fields = _FIELDS[stage]
        unknown = any(
            not e or not e.at or not identity(e.symbol, left.currency) or any(getattr(e, k) is None for k in fields)
            for e in (a, b)
        )
        if stage in ("order", "fill"):
            unknown |= any(
                not e or not e.order or (e.status or "").lower() in ("unknown", "pending", "unconfirmed")
                for e in (a, b)
            )
        if a and b:
            unknown |= a.symbol != b.symbol or (stage in ("order", "fill") and a.order != b.order)
        differences = [] if unknown else [k for k in (*fields, "at") if getattr(a, k) != getattr(b, k)]
        state = "unknown" if unknown else "different" if differences else "matched"

        def detail(event):
            if not event:
                return None
            return dict(
                symbol=event.symbol,
                at=event.at.astimezone(zone).isoformat() if event.at else None,
                **{f: getattr(event, f) for f in fields},
            )

        row = dict(
            key=key[0],
            stage=stage,
            state=state,
            expected=detail(a),
            actual=detail(b),
            differences=differences,
            next="verify_receipt" if stage in ("order", "fill") else "check_inputs",
        )
        if differences and result["first"] is None:
            result["first"] = row
        result["rows"].append(row)
    result["unknown"] = sum(r["state"] == "unknown" for r in result["rows"])
    result["next"] = (
        "verify_receipt"
        if (result["unknown"] or any(r != "matched" for r in recovery_rows))
        else (result["first"] or {}).get("next")
    )
    return result
