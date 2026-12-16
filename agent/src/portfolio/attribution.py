"""Investment results from a pinned personal journal, independent of strategy fit."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
import sqlite3
import zlib

from src.config.paths import get_runtime_root
from src.paper.fees import decimal, money
from src.portfolio.journal_returns import JournalReturns, session_amounts
from src.paper.prices import _CURRENCIES as _CURRENCY
from src.personal.settlement import dividend_only_credit, journal_flow, verify_settlement

_ZERO = Decimal(0)


def _check(left, right, day):
    # Position values and NAV were serialized through float. Compare the
    # difference at the ledger's reporting precision, not each side separately.
    if money(left - right):
        raise ValueError(f"journal_balance_mismatch: {day}")


def _verify_sessions(market, dates):
    """Check the opening chain even when the benchmark and journal share a gap."""
    from src.paper.calendar import session

    previous = None
    for label in dates:
        day = date.fromisoformat(label)
        if day.isoformat() != label or session(market, day) is None:
            raise ValueError(f"journal_unexpected_close: {market} {label}")
        if previous is not None:
            missing = previous + timedelta(days=1)
            while missing < day:
                if session(market, missing) is not None:
                    raise ValueError(f"journal_missing_close: {market} {missing}")
                missing += timedelta(days=1)
        previous = day


def _split_observations(daily, actions, anchor, through):
    """Compare units carried from a prior close, including in-kind transfers."""
    dates = sorted(daily)
    for previous, day in zip(dates, dates[1:]):
        if anchor < day <= through:
            exposed = daily[previous]["positions"].keys() | daily[day].get("transfers", {}).keys()
            for symbol in sorted(exposed):
                terms = actions.get(day, {}).get(symbol, {})
                yield day, symbol, decimal(terms.get("ratio", 1))


def _verify_marks(payload, daily, dates, market, check_mark=None):
    """Check transfers and restore exact position values in the private working copy."""
    if not payload:
        raise ValueError("journal_history_missing")
    from src.personal.study import RULES

    from src.personal.store import decode_history

    snapshot = decode_history(payload)
    prices = snapshot["prices"]
    benchmark = snapshot.get("benchmark") or RULES["benchmark"][market]
    calendar = prices[benchmark]["dates"]
    if [day for day in calendar if day >= dates[0]] != dates:
        raise ValueError("journal_calendar_mismatch")
    closes = {}

    def mark(symbol, day):
        if symbol not in closes:
            frame = prices[symbol]
            column = frame["columns"].index("close")
            series = dict(zip(frame["dates"], frame["rows"], strict=True))
            closes[symbol] = (series, column)
        series, column = closes[symbol]
        price = decimal(series[day][column])
        if price <= 0:
            raise ValueError("journal_invalid_mark")
        if check_mark is not None:
            check_mark(market, symbol, day, price)
        return price

    for index, day in enumerate(dates):
        row = daily[day]
        for symbol, pos in row["positions"].items():
            units = decimal(pos["qty"])
            if units <= 0 or units != int(units):
                raise ValueError(f"journal_quantity_mismatch: {day}")
            value = units * mark(symbol, day)
            _check(decimal(pos["value"]), value, day)
            pos["value"] = value
        for symbol, move in row.get("transfers", {}).items():
            if not index or decimal(move["mark"]) != mark(symbol, dates[index - 1]):
                raise ValueError(f"journal_transfer_mark_mismatch: {day}")


def _totals(effects):
    return {key: sum((v[key] for v in effects.values()), _ZERO) for key in ("price", "dividends", "fees")}


def _period(row, start, end, statement_csv, fx_csv, *, daily_book=None, check_mark=None, daily=None):
    if daily is None:
        daily = json.loads(row["daily"])
    inputs = json.loads(row["inputs"])
    dates = sorted(daily)
    if not dates or dates[-1] != row["through"]:
        raise ValueError("journal_coverage_missing")
    _verify_marks(row["payload"], daily, dates, row["market"], check_mark)
    # Average cost is not the observed value before the first transaction.
    skip = int(bool(inputs["initial"]))
    if len(dates) <= skip:
        raise ValueError("journal_opening_mark_missing")
    first = dates[skip] if start is None else start
    last = dates[-1] if end is None else end
    if first not in daily or last not in daily or first > last or first < dates[skip]:
        raise ValueError("journal_period_outside_coverage")
    chain = dates[: dates.index(last) + 1]
    _verify_sessions(row["market"], chain)
    index = dates.index(first)
    translation = None
    if fx_csv is not None:
        from src.portfolio.journal_fx import JournalTranslation

        translation = JournalTranslation(
            fx_csv, _CURRENCY[row["market"]], dates[index - 1] if index else "opening",
            dates[index: dates.index(last) + 1],
        )
    # Reconcile from the imported opening inventory, even for a later slice.
    # Initial cost is not a mark. The first close establishes its market value.
    prior = {"positions": inputs["initial"], "cash": inputs["cash"], "nav": inputs["cash"]}
    if (set(inputs["flows"]) | set(inputs.get("transfers", {}))) - daily.keys():
        raise ValueError("journal_flow_outside_coverage")
    trades = defaultdict(list)
    conversions = defaultdict(int)
    for record in json.loads(row["records"]):
        day = record["when"][:10]
        if day not in daily:
            raise ValueError("journal_trade_outside_coverage")
        codes = verify_settlement(record, _CURRENCY[row["market"]])
        if first <= day <= last:
            for code in sorted(codes):
                conversions[code] += 1
        trades[day].append(record)

    period = defaultdict(lambda: dict(price=_ZERO, dividends=_ZERO, fees=_ZERO))
    cash_flow = asset_flow = _ZERO
    returns = JournalReturns()
    curve = []
    statement_days = {}
    for day in chain:
        if day == first:
            opening = decimal(prior["nav"])
            cash_flow = asset_flow = _ZERO
        close = daily[day]
        flow = journal_flow(day, inputs, close)
        cash_move = decimal(inputs["flows"].get(day, 0))
        effects = defaultdict(period.default_factory)
        cash_flow += cash_move
        cash = decimal(prior["cash"]) + cash_move
        if cash < 0:
            raise ValueError(f"insufficient_opening_cash: {day}. Check the withdrawal date and opening balance.")
        qty = defaultdict(Decimal)
        for symbol, pos in prior["positions"].items():
            qty[symbol] = decimal(pos["qty"])
            if day >= first:
                effects[symbol]["price"] -= decimal(pos["value"])
        # The journal records raw, post-split units and actual dividend credits.
        for symbol, terms in inputs.get("actions", {}).get(day, {}).items():
            ratio = decimal(terms["ratio"])
            qty[symbol] *= ratio
            if ratio <= 0 or qty[symbol] != int(qty[symbol]):
                raise ValueError(f"journal_split_mismatch: {day}")
        moves = close.get("transfers", {})
        for symbol, move in moves.items():
            units = decimal(move["qty"])
            value = units * decimal(move["mark"])
            qty[symbol] += units
            if not units or units != int(units) or qty[symbol] < 0 or symbol in inputs.get("actions", {}).get(day, {}):
                raise ValueError(f"journal_transfer_mismatch: {day}")
            effects[symbol]["price"] -= value
            asset_flow += value
        for fill in trades[day]:
            symbol = fill["symbol"]
            fee = decimal(fill["fee"])
            if fee < 0:
                raise ValueError(f"journal_invalid_fee: {day}")
            effects[symbol]["fees"] += fee
            if fill["side"] == "dividend":
                amount = decimal(fill["amount"])
                if amount <= 0:
                    raise ValueError(f"journal_dividend_amount_required: {day}")
                cash += amount - fee
                effects[symbol]["dividends"] += amount
            elif fill["side"] in {"buy", "sell"}:
                units, price = decimal(fill["qty"]), decimal(fill["price"])
                if units <= 0 or units != int(units) or price <= 0:
                    raise ValueError(f"journal_invalid_fill: {day}")
                signed = units if fill["side"] == "buy" else -units
                cost = signed * price
                qty[symbol] += signed
                if qty[symbol] < 0:
                    raise ValueError(f"journal_quantity_mismatch: {day}")
                cash -= cost
                cash -= fee
                effects[symbol]["price"] -= cost
            else:
                raise ValueError("journal_unknown_activity")
        # The importer stores decimal cash as text, unlike marks and NAV.
        # Each account must fund its own close, before any FX or aggregation.
        if cash < 0:
            raise ValueError(f"unreconciled_cash: {day}. Check opening cash, transfers, trades and fees.")
        if cash != decimal(close["cash"]):
            raise ValueError(f"journal_balance_mismatch: {day}. Check the closing cash balance.")
        positions = close["positions"]
        if {s: n for s, n in qty.items() if n} != {s: decimal(p["qty"]) for s, p in positions.items()}:
            raise ValueError(f"journal_quantity_mismatch: {day}")
        # The saved float NAV can leave a residue after a full transfer.
        # Reconcile it first, then carry exact cash and marked lots into TWR.
        invested = sum((p["value"] for p in positions.values()), _ZERO)
        if "value" in close:
            _check(decimal(close["value"]), invested, day)
        nav = cash + invested
        _check(decimal(close["nav"]), nav, day)
        close.update(nav=nav, cash=cash)
        for symbol, pos in positions.items():
            effects[symbol]["price"] += decimal(pos["value"])
        # Validate the funding behind the opening balance before slicing.
        # Imported initial lots have no observed value until their first close.
        capital = decimal(prior["nav"]) + flow
        credit = _ZERO
        if day >= dates[skip] and capital <= 0:
            credit = dividend_only_credit(trades[day], _CURRENCY[row["market"]], close)
            if capital < 0 or credit is None:
                raise ValueError(f"journal_nonpositive_capital: {day}")
        if day < first:
            prior = close
            continue
        for symbol, contributions in effects.items():
            for key, amount in contributions.items():
                period[symbol][key] += amount
        terms = dict(cash_flow=cash_move, asset_flow=flow - cash_move, **_totals(effects))
        twr = returns.append(day, capital, nav, dividend_credit=credit)
        curve.append(dict(date=day, twr=twr, **session_amounts(day, capital - flow, nav, terms)))
        if statement_csv is not None:
            statement_days[day] = dict(closing=nav, closing_cash=decimal(close["cash"]), positions=positions, trades=trades[day], **terms)
        if daily_book is not None:
            daily_book[day] = dict(nav=nav, close=close, effects=effects, dividend_credit=credit, **terms)
        if translation is not None:
            translation.append(day, capital, nav, cash_move, flow - cash_move, effects=effects, close=close,
                               dividend_credit=credit)
        prior = close

    totals = _totals(period)
    net = totals["price"] + totals["dividends"] - totals["fees"]
    _check(opening + cash_flow + asset_flow + net, nav, last)
    parts = [
        {
            "symbol": s,
            **{k: float(money(v)) for k, v in values.items()},
            "net": float(money(values["price"] + values["dividends"] - values["fees"])),
        }
        for s, values in sorted(period.items())
    ]
    report = {
        "source_id": row["source_id"],
        "version": row["version"],
        "currency": _CURRENCY[row["market"]],
        "start": first,
        "end": last,
        "opening_close": dates[index - 1] if index else None,
        "opening": float(money(opening)),
        "closing": float(money(nav)),
        "cash_flow": float(money(cash_flow)),
        "asset_flow": float(money(asset_flow)),
        **{k: float(money(v)) for k, v in totals.items()},
        "net": float(money(net)),
        **returns.summary(),
        "positions": sorted(parts, key=lambda part: -abs(part["net"])),
        "curve": curve,
    }
    if conversions:
        report["converted_records"] = dict(sorted(conversions.items()))
    if translation is not None:
        report["translation"] = translation.report(opening, nav)
    if statement_csv is not None:
        from src.portfolio.statement import compare_statement

        report["statement"] = compare_statement(
            statement_csv, report, prior,
            dict(opening=opening, closing=nav, closing_cash=decimal(prior["cash"]),
                 cash_flow=cash_flow, asset_flow=asset_flow, **totals),
            statement_days,
        )
    return report


def journal_attribution(version: str, start: str | None = None, end: str | None = None,
                        *, statement_csv: str | None = None, fx_csv: str | None = None) -> dict:
    """Reconcile cash, securities and investment income from a stored import.

    Args:
        version: Exact immutable journal version returned by personal strategies.
        start: First session included, using the prior closing valuation.
        end: Last session included, defaulting to the journal cutoff.
        fx_csv: Optional native/reporting pair and dated closing exchange rates.
        statement_csv: Independent totals, end quantities and optional daily balances, holdings and trades.

    Returns:
        Per-instrument contributions and linked time-weighted returns after fees.

    Raises:
        ValueError: Unknown version, malformed evidence or unreconciled period.
    """
    from src.personal.store import store, study_with_history

    if not version or not (get_runtime_root() / "shadow" / "sources.db").is_file():
        raise ValueError("journal_version_unavailable")
    try:
        with store(readonly=True) as db:
            row = study_with_history(db, version)
        return _period(row, start, end, statement_csv, fx_csv)
    except (AttributeError, IndexError, KeyError, TypeError, InvalidOperation, sqlite3.Error, json.JSONDecodeError, zlib.error) as exc:
        raise ValueError("journal_evidence_unavailable") from exc
