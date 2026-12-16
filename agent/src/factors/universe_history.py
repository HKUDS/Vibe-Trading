"""Dated, user-supplied security master records for raw daily histories."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    day: str

    @model_validator(mode="after")
    def _day(self):
        if date.fromisoformat(self.day).isoformat() != self.day:
            raise ValueError("Use ISO session dates")
        return self


class Roster(_Record):
    """Complete roster effective on a session date, with its publication date."""

    known_on: str
    members: list[str] = Field(max_length=500)

    @model_validator(mode="after")
    def _validate(self):
        if date.fromisoformat(self.known_on) > date.fromisoformat(self.day):
            raise ValueError("A roster cannot apply before it was known")
        if len(set(self.members)) != len(self.members):
            raise ValueError("Duplicate constituent")
        return self


class Action(_Record):
    """Gross local cash per pre-event share and new shares per old share."""

    symbol: str
    ratio: Decimal = Field(default=Decimal(1), gt=0, max_digits=24)
    cash: Decimal = Field(default=Decimal(0), ge=0, max_digits=24)
    pay_date: str | None = None
    delist: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def _terms(self):
        if self.pay_date is not None and (
            date.fromisoformat(self.pay_date).isoformat() != self.pay_date
            or self.pay_date < self.day or not self.cash or self.delist
        ):
            raise ValueError("A cash dividend needs an ISO pay_date on or after its ex-date")
        if self.delist and (self.ratio != 1 or "cash" not in self.model_fields_set):
            raise ValueError("Delisting needs explicit cash consideration, including zero, and no split")
        return self


class ActionReference(BaseModel):
    """Separately sourced, complete split and dividend history in native units."""

    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(min_length=1, max_length=256)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    codes: list[str] = Field(min_length=1, max_length=500)
    start: str
    end: str
    actions: list[Action] = Field(max_length=50000)

    @model_validator(mode="after")
    def _validate(self):
        if (date.fromisoformat(self.start).isoformat() != self.start
                or date.fromisoformat(self.end).isoformat() != self.end or self.start > self.end):
            raise ValueError("Use ordered ISO session dates for the reference")
        seen = set()
        for row in self.actions:
            key = (row.symbol, row.day)
            if key in seen or not self.start <= row.day <= self.end or row.delist or (row.ratio == 1 and not row.cash):
                raise ValueError(f"Invalid or duplicate reference action: {key}")
            seen.add(key)
        return self

    def reconcile(self, config, *, fill_dates=False):
        """Reject one-sided, ambiguous or inconsistent native terms.

        Args:
            config: Frozen Alpha inputs, possibly clipped to a training fold.
            fill_dates: At import only, complete missing payment dates in config
                once every symbol, ratio and dividend has matched.

        Raises:
            ValueError: Missing coverage or different event sets or amounts.
        """
        start, end = config["start_date"][:10], config["end_date"][:10]
        codes = {c.removeprefix("local:") for c in config.get("alpha_portfolio", config)["codes"]}
        if (len(self.codes) != len(codes) or set(self.codes) != codes
                or date.fromisoformat(self.start) > date.fromisoformat(start)
                or date.fromisoformat(self.end) < date.fromisoformat(end)
                or not self.source.strip() or self.source.strip().lower() in {
                    config["source"], config.get("native_source"), "yahoo_native", "yfinance"
                }):
            raise ValueError("Supply an independent action reference covering every symbol and session")

        def index(rows):
            terms = {}
            for row in rows:
                key = (row.symbol, row.day)
                if row.symbol not in codes or key in terms:
                    raise ValueError(f"Unknown or duplicate reference action: {key}")
                if start <= row.day <= end and not row.delist:
                    terms[key] = row
            return terms

        actual = index(Action.model_validate(r) for r in config.get("corporate_actions", ()))
        expected = index(self.actions)
        for key in sorted(actual.keys() | expected.keys()):
            a, b = actual.get(key), expected.get(key)
            if (not a or not b or a.ratio != b.ratio or a.cash != b.cash
                    or (b.pay_date and (a.pay_date or not fill_dates) and a.pay_date != b.pay_date)):
                raise ValueError(f"Independent action mismatch for {key[0]} on {key[1]}. Verify native terms.")
        if fill_dates:
            for row in config.get("corporate_actions", ()):
                ref = expected.get((row["symbol"], row["day"]))
                if ref and ref.pay_date and not row.get("pay_date"):
                    row["pay_date"] = ref.pay_date


def validate_history(request, codes):
    """Check the full input contract before generating a strategy or reusing one.

    Args:
        request: Parsed strategy parameters.
        codes: Canonical symbol list.

    Raises:
        ValueError: Unrecognized, contradictory or incomplete dated inputs.
    """
    if request.actions and request.source != "local":
        raise ValueError("Supply unadjusted local OHLCV with explicit corporate actions")
    if any(a.symbol not in codes for a in request.actions):
        raise ValueError("Unknown action symbol")
    if len({(a.day, a.symbol) for a in request.actions}) != len(request.actions):
        raise ValueError("Duplicate corporate action for a symbol and session")
    retired = set()
    for row in sorted(request.actions, key=lambda r: r.day):
        if row.symbol in retired:
            raise ValueError("Action after delisting")
        if row.delist:
            retired.add(row.symbol)
    days = [r.day for r in request.membership]
    if days and (days != sorted(set(days)) or days[0] > request.start_date):
        raise ValueError("Supply ordered unique membership snapshots covering the history start")
    if any(not set(row.members) <= set(codes) for row in request.membership):
        raise ValueError("Unknown constituent")
