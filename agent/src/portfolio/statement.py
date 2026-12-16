"""Compare an independent period statement with one imported journal."""

from collections import Counter
import csv
from datetime import date
from decimal import Decimal
from io import StringIO
import re

from src.paper.fees import decimal, money

MAX_CHARS = 131072
_AMOUNTS = ("opening", "cash_flow", "asset_flow", "dividends", "fees", "closing", "closing_cash")
_DAILY = ("closing", "closing_cash", "cash_flow", "asset_flow", "dividends", "fees")
_FIELDS = {"start", "end", "currency", "positions", *_AMOUNTS}


def _amount(value):
    if not re.fullmatch(r"-?[0-9]{1,15}(?:\.[0-9]{1,2})?", value):
        raise ValueError
    return Decimal(value)


def _validate_symbol(symbol):
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,30}\.(US|HK|SH|SZ)", symbol):
        raise ValueError


def _quantity(symbol, value):
    _validate_symbol(symbol)
    if not re.fullmatch(r"[1-9][0-9]{0,14}", value):
        raise ValueError
    return int(value)


def _add_units(units, symbol, value):
    if symbol in units:
        raise ValueError
    units[symbol] = _quantity(symbol, value)


def _fill_amount(value):
    if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,8})?", value):
        raise ValueError
    return Decimal(value)


def _parse(text):
    if not isinstance(text, str) or not 0 < len(text) <= MAX_CHARS:
        raise ValueError("statement_size")
    fields, units, sessions, holdings = {}, {}, {}, {}
    width = None
    inventory_kind = None
    values, trades, fills, credits = {}, {}, {}, {}
    try:
        for row in csv.reader(StringIO(text.removeprefix("\ufeff")), strict=True):
            if not row:
                continue
            if row[0].strip() in ("trades", "fills", "credits"):
                kind, day, count, *cells = (cell.strip() for cell in row)
                series = {"trades": trades, "fills": fills, "credits": credits}[kind]
                stride = 3 if kind == "credits" else 5
                if (day in series or date.fromisoformat(day).isoformat() != day
                        or len(cells) % stride or count != str(len(cells) // stride)):
                    raise ValueError
                series[day] = {} if kind == "trades" else Counter()
                amount = _fill_amount if kind == "fills" else _amount
                for index in range(0, len(cells), stride):
                    if kind == "credits":
                        symbol, gross, fee = cells[index:index + 3]
                        _validate_symbol(symbol)
                        gross, fee = _fill_amount(gross), _fill_amount(fee)
                        if gross <= 0:
                            raise ValueError
                        credits[day][symbol, gross, fee] += 1
                        continue
                    symbol, side, quantity, value, fee = cells[index:index + 5]
                    units_filled = _quantity(symbol, quantity)
                    value, fee = amount(value), amount(fee)
                    if side not in ("buy", "sell") or value <= 0 or fee < 0:
                        raise ValueError
                    if kind == "fills":
                        fills[day][symbol, side, units_filled, value, fee] += 1
                    elif (symbol, side) in trades[day]:
                        raise ValueError
                    else:
                        trades[day][symbol, side] = (units_filled, value, fee)
                continue
            if row[0].strip() in ("holdings", "valued"):
                kind, day, count, *cells = (cell.strip() for cell in row)
                if inventory_kind not in (None, kind):
                    raise ValueError
                inventory_kind = kind
                stride = 3 if kind == "valued" else 2
                if (day in holdings or date.fromisoformat(day).isoformat() != day
                        or len(cells) % stride or count != str(len(cells) // stride)):
                    raise ValueError
                holdings[day] = {}
                if kind == "valued":
                    values[day] = {}
                for index in range(0, len(cells), stride):
                    symbol = cells[index]
                    _add_units(holdings[day], symbol, cells[index + 1])
                    if kind == "valued":
                        amount = _amount(cells[index + 2])
                        if amount < 0:
                            raise ValueError
                        values[day][symbol] = amount
                continue
            if row[0].strip() == "daily":
                if len(row) not in (4, 8) or width not in (None, len(row)):
                    raise ValueError
                width = len(row)
                day = row[1].strip()
                if day in sessions or date.fromisoformat(day).isoformat() != day:
                    raise ValueError
                balances = [_amount(cell.strip()) for cell in row[2:]]
                if width == 8 and min(balances[-2:]) < 0:
                    raise ValueError
                sessions[day] = dict(zip(_DAILY, balances))
                continue
            key, value = (cell.strip() for cell in row)
            if key.startswith("qty."):
                _add_units(units, key[4:], value)
            elif key in _FIELDS and key not in fields:
                if key in _AMOUNTS:
                    value = _amount(value)
                fields[key] = value
            else:
                raise ValueError
        if fields.keys() != _FIELDS or fields["positions"] != str(len(units)):
            raise ValueError
        for key in ("start", "end"):
            if date.fromisoformat(fields[key]).isoformat() != fields[key]:
                raise ValueError
        if fields["start"] > fields["end"] or min(fields["fees"], fields["dividends"]) < 0:
            raise ValueError
    except (csv.Error, ValueError) as exc:
        raise ValueError("statement_invalid: check required rows, amounts, position count and daily rows") from exc
    return fields, units, sessions, holdings, values, trades, fills, credits


def compare_statement(text, report, closing, totals, daily):
    """Return signed journal-minus-statement differences without storing the upload.

    Args:
        text: Period totals, units and optional daily rows in native currency.
        report: Pinned journal period.
        closing: Final journal session with cash and positions.
        totals: Unrounded journal amounts before conversion to display floats.
        daily: Journal amounts, closing positions and trade records by selected trading session.

    Returns:
        Checked field count and differences in native currency or whole units.

    Raises:
        ValueError: Malformed input or incompatible scope.
    """
    fields, units, sessions, holdings, values, trades, fills, credits = _parse(text)
    if any(fields[key] != report[key] for key in ("currency", "start", "end")):
        raise ValueError("statement_scope_mismatch: select matching dates and currency")
    differences = []

    def check(field, actual, expected):
        if actual != expected:
            differences.append(dict(field=field, journal=str(actual), statement=str(expected),
                                    difference=str(actual - expected)))

    def compare_positions(prefix, held, expected, amounts=None):
        symbols = sorted(held.keys() | expected.keys())
        for symbol in symbols:
            actual = int(decimal(held[symbol]["qty"])) if symbol in held else 0
            check(prefix + "qty." + symbol, actual, expected.get(symbol, 0))
            if amounts is not None:
                value = decimal(held[symbol]["value"]) if symbol in held else Decimal(0)
                check(prefix + "market_value." + symbol, money(value), money(amounts.get(symbol, Decimal(0))))
        return len(symbols) * (2 if amounts is not None else 1)

    coverage = {}
    checked = 0
    if sessions or holdings or trades or fills or credits:
        for rows in (sessions, holdings, trades, fills, credits):
            if rows and rows.keys() != daily.keys():
                raise ValueError(f"statement_session_mismatch: {min(rows.keys() ^ daily.keys())}")
        checked_fields = list(next(iter(sessions.values()), {}))
        if holdings:
            checked_fields.extend(("positions", "qty"))
        if values:
            checked_fields.append("market_value")
        if trades:
            checked_fields.extend(("trade_groups", "trade_qty", "trade_gross", "trade_fees"))
        if fills:
            checked_fields.append("fill_count")
        if credits:
            checked_fields.append("credit_count")
        changed = []
        for day, actual in daily.items():
            before = len(differences)
            prefix = f"daily.{day}."
            for key, expected in sessions.get(day, {}).items():
                check(prefix + key, money(actual[key]), money(expected))
                checked += 1
            if holdings:
                held = actual["positions"]
                check(prefix + "positions", len(held), len(holdings[day]))
                checked += 1 + compare_positions(prefix, held, holdings[day], values.get(day))
            if trades:
                # Aggregate partial fills by gross side, never by net change.
                groups = {}
                for fill in actual["trades"]:
                    side = fill["side"]
                    if side == "dividend":
                        continue
                    key = (fill["symbol"], side)
                    qty, gross, fees = groups.get(key, (0, Decimal(0), Decimal(0)))
                    units_filled = int(decimal(fill["qty"]))
                    groups[key] = (qty + units_filled, gross + units_filled * decimal(fill["price"]),
                                   fees + decimal(fill["fee"]))
                expected_groups = trades[day]
                check(prefix + "trade_groups", len(groups), len(expected_groups))
                checked += 1
                empty = (0, Decimal(0), Decimal(0))
                for key in sorted(groups.keys() | expected_groups.keys()):
                    symbol, side = key
                    label = prefix + side + "."
                    qty, gross, fees = groups.get(key, empty)
                    n, amount, fee = expected_groups.get(key, empty)
                    check(label + "qty." + symbol, qty, n)
                    check(label + "gross." + symbol, money(gross), money(amount))
                    check(label + "fees." + symbol, money(fees), money(fee))
                    checked += 3
            if fills:
                # Equal fills can legitimately repeat. Compare their multiplicity,
                # independent of order and before rounding to currency precision.
                observed = Counter(
                    (f["symbol"], f["side"], int(decimal(f["qty"])), decimal(f["price"]), decimal(f["fee"]))
                    for f in actual["trades"] if f["side"] != "dividend"
                )
                expected_fills = fills[day]
                check(prefix + "fill_count", observed.total(), expected_fills.total())
                checked += 1
                for key in sorted(observed.keys() | expected_fills.keys()):
                    symbol, side, quantity, price, fee = key
                    label = f"fill|{symbol}|{side}|{quantity}|{price.normalize():f}|{fee.normalize():f}"
                    check(prefix + label, observed[key], expected_fills[key])
                    checked += 1
            if credits:
                observed = Counter(
                    (f["symbol"], decimal(f["amount"]), decimal(f["fee"]))
                    for f in actual["trades"] if f["side"] == "dividend"
                )
                expected_credits = credits[day]
                check(prefix + "credit_count", observed.total(), expected_credits.total())
                checked += 1
                for key in sorted(observed.keys() | expected_credits.keys()):
                    symbol, gross, fee = key
                    label = f"credit|{symbol}|{gross.normalize():f}|{fee.normalize():f}"
                    check(prefix + label, observed[key], expected_credits[key])
                    checked += 1
            if len(differences) > before:
                changed.append(day)
        coverage["daily"] = dict(sessions=len(daily), fields=checked_fields,
                                 mismatched_sessions=len(changed), first_difference=next(iter(changed), None))
    for key in _AMOUNTS:
        check(key, money(totals[key]), money(fields[key]))
    checked += compare_positions("", closing["positions"], units)
    return dict(matched=not differences, checked=checked + len(_AMOUNTS),
                differences=differences, **coverage)
