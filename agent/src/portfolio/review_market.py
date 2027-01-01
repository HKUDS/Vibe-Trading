"""Read-only look-through and price evidence for a dated portfolio."""

from collections import defaultdict
from datetime import date, datetime
from statistics import stdev
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from .normalization import listing_symbol
from .rebalance import propose_rebalance


class Evidence(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


Text = Annotated[str, Field(min_length=1, max_length=240)]
Fraction = Annotated[float, Field(ge=0, le=1, strict=True)]
Price = Annotated[float, Field(gt=0, le=1e12, strict=True)]
Money = Annotated[float, Field(ge=-1e15, le=1e15, strict=True)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


def identity(symbol, currency=None):
    """Require a qualified exchange listing. Never infer a venue from a name."""
    if not symbol or "." not in symbol:
        return None
    code = listing_symbol(dict(symbol=symbol, currency=currency))
    if code:
        ticker, _, market = code.rpartition(".")
        return market + ":" + (ticker.lstrip("0") if market == "HK" else ticker)


class Component(Evidence):
    symbol: Text | None = Field(None, description="Underlying exchange-qualified symbol, e.g. AAPL.US; not bare AAPL or canonical US:AAPL. Unknown identity stays null and uncovered.")
    pct_of_net_assets: Annotated[float, Field(ge=0, le=100, strict=True)]


class Disclosure(Evidence):
    fund: Text = Field(description="Held fund canonical ID from book.rows, e.g. US:SPY. Holdings below use qualified symbols such as AAPL.US instead.")
    kind: Literal["equity_etf", "other", "unknown"]
    source: Text
    as_of: date
    available_at: AwareDatetime
    holdings: list[Component] = Field(max_length=5000)


def coverage(snapshot, basket, disclosures=()):
    """Reconcile the risk tool denominator separately from one-level exposure."""
    from .service import PortfolioService, _NON_EQUITY_ASSET_TYPES

    nav = snapshot.get("totals", {}).get("usd")
    cash = snapshot.get("valuation", {}).get("cash_usd")
    positions = snapshot.get("positions", [])
    rows, values, portions = [], defaultdict(float), defaultdict(list)
    weights = basket["weights"]
    aliases = {identity(k): k for k in weights}
    issues = []
    try:
        propose_rebalance(snapshot, {"CASH": 1})
    except (ValueError, KeyError, ArithmeticError, TypeError) as exc:
        issues.append(str(exc) if isinstance(exc, ValueError) else "incomplete")
    if any(
        a.get("import_metadata", {}).get("valuation_basis") if a.get("import_metadata") else False
        for a in snapshot["accounts"]
    ):
        issues.append("import_scope")
    if any(a.get("valuation_basis") or a.get("include_cash") is False for a in snapshot["accounts"]):
        issues.append("partial_scope")
    if any(p.get("asset_type") == "contract" or p.get("contract_exposure_usd") is not None for p in positions):
        issues.append("contracts")

    def fraction(amount):
        return amount / nav if amount is not None and not issues and nav and nav > 0 else None

    skipped = set()
    for p in positions:
        symbol = listing_symbol(p)
        if symbol and not p.get("priced") and p.get("asset_type") not in _NON_EQUITY_ASSET_TYPES:
            skipped.add(identity(symbol))
    for p in positions:
        key = PortfolioService._combine_holdings([p])[0]["canonical_id"]
        symbol = listing_symbol(p)
        value = p.get("market_value_usd") if p.get("priced") else None
        kind = str(p.get("asset_type") or "").lower()
        routed = aliases.get(identity(symbol))
        if value is None:
            reason = "unpriced"
        elif kind in _NON_EQUITY_ASSET_TYPES:
            reason = kind
        elif not symbol:
            reason = "unresolved"
        elif value <= 0:
            reason = "nonpositive"
        elif identity(symbol) in skipped:
            reason = "incomplete"
        elif not routed:
            reason = "top_50"
        else:
            reason = None
        if not reason:
            values[routed] += value
        rows.append(
            dict(
                id=key,
                symbol=symbol,
                kind=kind,
                usd=value,
                weight=fraction(value),
                exposure_usd=p.get("contract_exposure_usd"),
                reason=reason,
                source=p.get("broker"),
                at=p.get("price_as_of"),
                currency=p.get("price_currency") or p.get("currency"),
            )
        )
    for row in rows:
        routed = aliases.get(identity(row["symbol"]))
        row["basket"] = weights[routed] * row["usd"] / values[routed] if not row["reason"] else None
    total = sum(values.values())
    funds = {d.fund: d for d in disclosures}
    if len(funds) != len(disclosures) or funds.keys() - {r["id"] for r in rows}:
        raise ValueError("duplicate_or_unheld_fund")
    residual = []
    cutoff = datetime.fromisoformat(snapshot["created_at"])
    for row in rows:
        key, amount = row["id"], row["usd"]
        report = funds.get(key)
        if not report:
            if row["kind"] in ("stock", "equity") and row["symbol"] and amount and amount > 0:
                portions[key].append(dict(source="direct", usd=amount, weight=fraction(amount)))
            else:
                residual.append(dict(id=key, usd=amount, reason=row["reason"] or "unknown_type"))
            continue
        stamp = dict(
            as_of=str(report.as_of), source=report.source, fund=key, available_at=report.available_at.isoformat()
        )
        if (
            report.kind != "equity_etf"
            or not row["symbol"]
            or row["kind"] not in ("stock", "equity", "fund", "etf")
            or not amount
            or amount <= 0
            or report.available_at > cutoff
            or report.as_of > report.available_at.date()
        ):
            residual.append(dict(**stamp, usd=amount, reason="unsupported_or_unavailable"))
            continue
        used = 0
        seen = set()
        if sum(c.pct_of_net_assets for c in report.holdings) > 100 + 1e-8:
            raise ValueError("excess_disclosure")
        for c in report.holdings:
            underlying = identity(c.symbol)
            if not underlying or underlying in funds:
                continue
            if underlying in seen:
                raise ValueError("duplicate_constituent")
            seen.add(underlying)
            contribution = amount * c.pct_of_net_assets / 100
            used += contribution
            portions[underlying].append(dict(**stamp, usd=contribution, weight=fraction(contribution)))
        residual.append(dict(**stamp, usd=max(0, amount - used), reason="undisclosed"))
    lookthrough = []
    for key, legs in portions.items():
        value = sum(leg["usd"] for leg in legs)
        lookthrough.append(dict(id=key, usd=value, weight=fraction(value), contributions=legs))
    return dict(
        nav_usd=nav,
        cash_usd=cash,
        covered_usd=total,
        coverage=fraction(total),
        cash_weight=fraction(cash),
        issues=issues,
        rows=rows,
        residual=residual,
        lookthrough=sorted(lookthrough, key=lambda item: -item["usd"]),
    )


class Quote(Evidence):
    source: Text
    symbol: Text
    at: AwareDatetime
    timezone: Text
    session: Text
    currency: Currency
    unit: Text
    adjustment: Text
    price: Price

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("timezone") from exc
        return value


def quotes(pair):
    """Compare independent marks only when the full basis is known."""
    from src.paper.fees import decimal, money

    left, right = pair
    conflicts = []
    if not right or left.source.casefold() == right.source.casefold():
        conflicts.append("second_source")
    else:
        for key in ("symbol", "at", "timezone", "session", "currency", "unit", "adjustment"):
            value = getattr(left, key)
            if value != getattr(right, key) or str(value).lower() in ("unknown", "n/a", "?"):
                conflicts.append(key)
        if not identity(left.symbol, left.currency):
            conflicts.append("listing")
    rows = [q.model_dump(mode="json") for q in pair if q]
    if conflicts:
        return dict(rows=rows, conflicts=conflicts, difference=None)
    a, b = decimal(left.price), decimal(right.price)
    raw_difference = float(b - a)
    # Display USD closes at cents. Do not erase sub-cent precision in the
    # underlying marks or impose US display precision on other exchanges.
    if left.currency == "USD" and left.session == "close" and min(a, b) >= 1:
        a, b = money(a), money(b)
        for row, price in zip(rows, (a, b)):
            row["display_price"] = float(price)
    return dict(rows=rows, conflicts=[], difference=float(b - a), raw_difference=raw_difference)


class Period(Evidence):
    start: date
    end: date
    benchmark_return: Money = Field(description="Cumulative total return over exactly start..end. Multi-year annualized figures are not cumulative returns.")
    nav_return: Money | None = Field(None, description="Issuer cumulative NAV total return over start..end, including distributions; not a raw NAV price ratio across dividends.")
    market_return: Money | None = Field(None, description="Cumulative market-price total return over start..end, on the same distribution basis.")


class Fund(Evidence):
    symbol: Text
    benchmark: Text
    currency: Currency
    source: Text
    as_of: date
    fee: Fraction | None = None
    periods: list[Period] = Field(
        max_length=240,
        description="Identical ordered non-overlapping cumulative total-return windows on both funds. Do not mix overlapping month/YTD/1y or annualized 3y/5y/10y figures. Use one matched 1y window when that is all the issuer provides; tracking error then stays unknown. Pass [] on both for costs or quotes only.",
    )
    bid: Price | None = None
    ask: Price | None = None
    price: Price | None = None
    quote_at: AwareDatetime | None = None
    quote_source: Text | None = None
    official_nav: Price | None = None
    nav_at: AwareDatetime | None = None


def compare_funds(pair):
    """Compare issuer total returns over identical, non-overlapping periods."""
    a, b = pair
    if (
        not identity(a.symbol, a.currency)
        or not identity(b.symbol, b.currency)
        or identity(a.symbol) == identity(b.symbol)
        or a.currency != b.currency
        or a.benchmark != b.benchmark
        or a.benchmark.lower() == "unknown"
    ):
        raise ValueError("fund_identity_or_benchmark")

    def windows(f):
        return [(p.start, p.end, p.benchmark_return) for p in f.periods]

    if windows(a) != windows(b):
        raise ValueError("period_mismatch: use identical start/end dates and benchmark total returns on both funds")
    if not a.periods and not any(
        f.fee is not None or (f.bid and f.ask and f.quote_at and f.quote_source) for f in pair
    ):
        raise ValueError("Supply dated fund fees, bid/ask evidence or matching total-return periods")
    synced = bool(a.quote_at and a.quote_at == b.quote_at and a.quote_source and b.quote_source)
    rows = []
    for f in pair:
        periods, diffs, prior = [], [], None
        for p in f.periods:
            if p.end <= p.start or prior and prior > p.start or p.end > f.as_of:
                raise ValueError("period_mismatch: use ordered non-overlapping windows ending by as_of; "
                                 "compare one common 1-year window rather than overlapping month/YTD/multi-year figures")
            prior = p.end
            diff = p.nav_return - p.benchmark_return if p.nav_return is not None else None
            if diff is not None:
                diffs.append(diff)
            periods.append(dict(**p.model_dump(mode="json"), tracking_difference=diff))
        spread = premium = None
        if synced and f.quote_at.date() == f.as_of and f.bid and f.ask and f.ask >= f.bid:
            spread = 2 * (f.ask - f.bid) / (f.ask + f.bid)
        if synced and f.quote_at.date() == f.as_of and f.nav_at == f.quote_at and f.official_nav and f.price:
            premium = f.price / f.official_nav - 1
        durations = [(p.end - p.start).days for p in f.periods]
        equal_periods = len(set(durations)) == 1 or any(
            all(lo <= x <= hi for x in durations) for lo, hi in ((28, 31), (89, 92), (365, 366))
        )
        rows.append(
            dict(
                **f.model_dump(mode="json", exclude={"periods"}),
                periods=periods,
                tracking_error=stdev(diffs) if len(diffs) == len(periods) > 1 and equal_periods else None,
                spread=spread,
                premium=premium,
            )
        )
    return dict(rows=rows, aligned=synced, quote_times_aligned=synced,
                aligned_basis="quote_timestamps_only", matched_return_periods=len(a.periods))


class CloseCheck(Evidence):
    symbol: Text
    currency: Currency
    day: date
    sources: tuple[
        Literal["sina", "yfinance", "eastmoney", "akshare"], Literal["sina", "yfinance", "eastmoney", "akshare"]
    ]


def close_check(check):
    """Request two raw closes only on demand. Reject fallback as independent evidence."""
    from datetime import UTC
    from src.market_data import fetch_market_data
    from src.paper.prices import normalize
    from src.paper.calendar import session, _CONFIG

    symbol, market = normalize(check.symbol)
    s = session(market, check.day)
    if (
        symbol != check.symbol
        or not identity(symbol, check.currency)
        or len(set(check.sources)) != 2
        or not s
        or not s.scheduled
        or s.closes > datetime.now(UTC)
    ):
        raise ValueError("choose two sources and a completed exchange session")
    rows = []
    gaps = []
    diagnostics = {}
    day = str(check.day)
    for src in check.sources:
        try:
            output = fetch_market_data(
                codes=[symbol],
                start_date=day,
                end_date=day,
                source=src,
                as_frames=True,
                include_provenance=True,
                adjustment="raw",
                max_fallback_attempts=0,
            )
            meta = output.get("_provenance", {}).get(symbol, {})
            frame = output.get(symbol)
            if (
                frame is None
                or len(frame) != 1
                or str(frame.index[0])[:10] != day
                or meta.get("source") != src
                or meta.get("fallback_used")
                or meta.get("quote_currency") != check.currency
                or meta.get("adjustment") != "raw"
            ):
                gaps.append(src)
                diagnostics[src] = output.get("_diagnostics", {}).get(symbol) or dict(reason="unverified_close_basis")
                continue
            rows.append(
                Quote(
                    source=src,
                    symbol=symbol,
                    at=s.closes,
                    timezone=_CONFIG["markets"][market]["timezone"],
                    currency=check.currency,
                    price=float(frame.iloc[0]["close"]),
                    unit="share",
                    adjustment="raw",
                    session="close",
                )
            )
        except (ValueError, RuntimeError, OSError, KeyError, IndexError) as exc:
            gaps.append(src)
            diagnostics[src] = dict(reason="source_request_failed", error_kind=type(exc).__name__)
    if not rows:
        return dict(rows=[], conflicts=["no_verified_close"], difference=None, missing=gaps, source_gaps=diagnostics)
    return dict(**quotes(rows if len(rows) == 2 else [rows[0], None]), missing=gaps, source_gaps=diagnostics)
