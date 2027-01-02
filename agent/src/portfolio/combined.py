"""Read-only attribution over separately reconciled personal journals."""

from collections import Counter
from decimal import Decimal, DecimalException
import json
import re
import sqlite3
import zlib

from src.config.paths import get_runtime_root
from src.paper.fees import decimal, money
from src.portfolio.journal_fx import InstrumentAttribution
from src.portfolio.journal_returns import JournalReturns, session_amounts
from src.personal.store import source_origin, store, study_with_history
from src.portfolio.attribution import _period, _split_observations
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES
from src.portfolio.statement import MAX_CHARS

_TERMS = ("cash_flow", "asset_flow", "price", "dividends", "fees")
_ZERO = Decimal(0)


def _books(versions, anchor, through):
    books = []
    seen = set()
    if not (get_runtime_root() / "shadow" / "sources.db").is_file():
        raise ValueError("journal_version_unavailable")
    with store(readonly=True) as db:
        db.execute("BEGIN")
        for version in versions:
            row = study_with_history(db, version)
            root = source_origin(db, row)
            if root in seen:
                raise ValueError("distinct_journal_sources_required")
            seen.add(root)
            daily = json.loads(row["daily"])
            books.append((row, daily))
    common = sorted(set.intersection(*(set(days) for _, days in books)))
    if len(common) < 2:
        raise ValueError("journal_common_closes_required")
    first = common[0] if anchor is None else anchor
    last = common[-1] if through is None else through
    if first not in common or last not in common or first >= last:
        raise ValueError("journal_common_closes_required")
    # Compare only marks actually used, including the previous close used
    # for a transfer even when its recipient held nothing at that close.
    shared_prices = {}
    shared_splits = {}

    def check_mark(market, symbol, day, price):
        if first <= day <= last and shared_prices.setdefault((market, symbol, day), price) != price:
            raise ValueError(f"journal_conflicting_mark: {market} {symbol} {day}")

    accounts = []
    for row, daily in books:
        begin = min(day for day in daily if day > first)
        marks = {}
        report = _period(row, begin, last, None, None, daily_book=marks, check_mark=check_mark, daily=daily)
        actions = json.loads(row["inputs"]).get("actions", {})
        for day, symbol, ratio in _split_observations(daily, actions, first, last):
            market = row["market"]
            if shared_splits.setdefault((market, symbol, day), ratio) != ratio:
                raise ValueError(f"journal_conflicting_split: {market} {symbol} {day}")
        accounts.append(dict(version=row["version"], market=row["market"], currency=report["currency"],
                             nav=decimal(daily[first]["nav"]), close=daily[first], marks=marks))
    return first, last, accounts


def _rates(text, base, foreign, days):
    if not foreign:
        if text is not None:
            raise ValueError("journal_fx_unneeded")
        return {day: {base: Decimal(1)} for day in days}
    if not isinstance(text, str) or not 0 < len(text) <= MAX_CHARS:
        raise ValueError("journal_fx_size")
    header, *rows = text.removeprefix("\ufeff").splitlines() or [""]
    if [s.strip() for s in header.split(",")] != [base, *foreign]:
        raise ValueError("journal_fx_pair: " + ",".join([base, *foreign]))
    if len(rows) > len(days):
        raise ValueError("journal_fx_coverage")
    table = {}
    for index, day in enumerate(days):
        values = [v.strip() for v in rows[index].split(",")] if index < len(rows) else []
        if len(values) != len(foreign) + 1 or values[0] != day:
            raise ValueError(f"journal_fx_invalid: expected {day},rates")
        table[day] = {base: Decimal(1)}
        for code, raw in zip(foreign, values[1:], strict=True):
            if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,12})?", raw) or Decimal(raw) <= 0:
                raise ValueError(f"journal_fx_invalid: expected {day},{code}")
            table[day][code] = Decimal(raw)
    return table


def _summary(parts, allocation=None):
    net = parts["price"] + parts["dividends"] - parts["fees"] + parts["fx_effect"]
    if money(parts["opening"] + parts["cash_flow"] + parts["asset_flow"] + net - parts["closing"]):
        raise ValueError("journal_combined_balance_mismatch")
    report = {k: float(money(v)) for k, v in dict(parts, net=net).items()}
    if allocation is not None:
        report.update(allocation.report(net))
    return report


def _aggregate(books, days, rates, detail_date, account_breakdown):
    parts = [Counter(opening=b["nav"] * rates[days[0]][b["currency"]]) for b in books]
    previous = sum(p["opening"] for p in parts)
    detail = {}
    for book in books:
        book["source_close"] = days[0]
        if account_breakdown:
            book["allocation"] = InstrumentAttribution()
    allocation = InstrumentAttribution()
    returns = JournalReturns()
    curve = [dict(date=days[0], nav=float(previous), flow=0, twr=0, closed=[])]
    for before, day in zip(days, days[1:]):
        closed = set()
        contributions = InstrumentAttribution()
        daily = Counter()
        rows = []
        capital = nav = dividend_credit = _ZERO
        for book, part in zip(books, parts, strict=True):
            code = book["currency"]
            old, new = rates[before][code], rates[day][code]
            mark = book["marks"].get(day)
            native_opening = book["nav"]
            source_opening = book["source_close"]
            if mark is None:
                closed.add(book["market"])
            else:
                dividend_credit += mark["dividend_credit"] * new
                book["nav"] = mark["nav"]
                book["source_close"] = day
                book["close"] = mark["close"]
            account_day = InstrumentAttribution() if account_breakdown else contributions
            account_day.append(day, book["market"], old, new, book["nav"], book["close"],
                               mark["effects"] if mark else {})
            if account_breakdown:
                contributions.merge(account_day)
                book["allocation"].merge(account_day)
            terms = {key: mark[key] * old if mark else _ZERO for key in _TERMS}
            terms["fx_effect"] = book["nav"] * (new - old)
            daily.update(terms)
            part.update(terms)
            part["closing"] = book["nav"] * new
            # Cancel withdrawals in native units before translating each
            # account. Subtracting a large translated flow from the whole
            # portfolio can erase another account's remaining capital.
            funded = native_opening + mark["cash_flow"] + mark["asset_flow"] if mark else native_opening
            capital += funded * old
            nav += part["closing"]
            if day == detail_date:
                terms.update(opening=native_opening * old, closing=part["closing"])
                rows.append(dict(version=book["version"], market=book["market"], native_currency=code,
                                 native_opening=str(native_opening), native_closing=str(book["nav"]),
                                 opening_rate=str(old), closing_rate=str(new), closed=mark is None,
                                 source_opening=source_opening, source_close=book["source_close"],
                                 **_summary(terms, account_day if account_breakdown else None)))
        allocation.merge(contributions)
        if rows:
            detail["daily_detail"] = dict(
                date=day, previous_date=before, accounts=rows,
                **_summary(dict(daily, opening=previous, closing=nav), contributions),
            )
        twr = returns.append(day, capital, nav, dividend_credit=dividend_credit)
        curve.append(dict(date=day, closed=sorted(closed), twr=twr,
                          **session_amounts(day, previous, nav, daily)))
        previous = nav
    total = Counter()
    accounts = []
    for book, part in zip(books, parts, strict=True):
        total.update(part)
        accounts.append(dict(version=book["version"], market=book["market"], native_currency=book["currency"],
                             sessions=len(book["marks"]), **_summary(part, book.get("allocation"))))
    return dict(**_summary(total, allocation), accounts=accounts, curve=curve, **returns.summary(), **detail)


def combined_attribution(versions, currency, *, anchor=None, through=None, fx_csv=None, detail_date=None,
                         account_breakdown=False):
    """Compare distinct personal journals in a chosen reporting currency.

    Args:
        versions: Two to twenty exact private journal versions.
        currency: Portfolio reporting currency.
        anchor: Common closing date used as the opening mark.
        through: Last included common closing date.
        account_breakdown: Include reconciled per-instrument amounts for each exact journal version.
        detail_date: Optional union session after the opening close to reconcile by account.
        fx_csv: Reporting currency first, then sorted foreign currencies.
            Each date supplies reporting units per foreign unit.

    Returns:
        A dated rate template or a reconciled combined report.

    Raises:
        ValueError: Missing or inconsistent journal, calendar, lineage or FX.
    """
    if not isinstance(versions, list) or not 2 <= len(versions) <= 20 or not all(
        isinstance(v, str) and v for v in versions
    ):
        raise ValueError("distinct_journal_sources_required")
    if currency not in DISPLAY_RATE_CURRENCIES:
        raise ValueError("journal_invalid_currency")
    try:
        first, last, accounts = _books(versions, anchor, through)
        # _period checks every exchange session through last, including
        # the opening chain. Absence from the union now means a closure.
        days = [first, *sorted({day for book in accounts for day in book["marks"]})]
        if detail_date is not None and detail_date not in days[1:]:
            raise ValueError("journal_detail_date: select a session after the opening close")
        foreign = sorted({a["currency"] for a in accounts} - {currency})
        scope = dict(currency=currency, anchor=first, through=last, sessions=len(days) - 1)
        if foreign and fx_csv is None:
            template = "\n".join([",".join([currency, *foreign]), *(d + "," * len(foreign) for d in days)])
            return dict(**scope, status="rates_required", template=template)
        rates = _rates(fx_csv, currency, foreign, days)
        return dict(**scope, status="ok", **_aggregate(accounts, days, rates, detail_date, account_breakdown),
                    rates={d: {c: str(row[c]) for c in foreign} for d, row in rates.items()} if foreign else {})
    except (AttributeError, IndexError, KeyError, TypeError, DecimalException, sqlite3.Error,
            json.JSONDecodeError, zlib.error) as exc:
        raise ValueError("journal_evidence_unavailable") from exc
