"""Reconcile two portfolio valuations without inferring fills or cash flows."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any

from src.portfolio.compatibility import partial_valuation_basis
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES
from src.portfolio.imports import aware_time
from src.portfolio.normalization import listing_symbol
from src.portfolio.wire import wire_number

_ZERO = Decimal(0)


def _decimal(value: object) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("invalid_amount")
    return result


def _scope(snapshot):
    accounts = snapshot["accounts"]
    scope = {
        a["source_id"]: (
            a["profile_id"], a["source_kind"], a["include_cash"], a.get("binding_key"), a.get("read_origin"),
            a.get("observed_account_key"), a.get("broker"), a.get("environment"),
        )
        for a in accounts if a["status"] == "ok" and type(a["include_cash"]) is bool
    }
    if not scope or len(scope) != len(accounts):
        raise ValueError("incomplete_accounts")
    return scope


class _MissingRate(ValueError):
    """A held instrument lacks a usable rate on its observation date."""


def _side(quantity):
    return "long" if quantity > 0 else "short" if quantity < 0 else "flat"


def checked_lot(row, rates):
    """Validate a priced spot lot before combining it with any other position.

    Args:
        row: One normalized position from a stored snapshot.
        rates: That snapshot's currency units per USD.

    Returns:
        Quantity, native unit price and conversion rate as decimals.

    Raises:
        ValueError: If the recorded USD value cannot be reproduced.
    """
    try:
        rate = _decimal(rates[row.get("price_currency") or row["currency"]])
        if rate <= 0 or _decimal(rates["USD"]) != 1:
            raise ValueError
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise _MissingRate("Cannot reconcile exchange rates. Refresh the portfolio.") from exc
    try:
        price = _decimal(row["market_price"])
        units = _decimal(row["quantity"])
        if (row["priced"] is not True or price <= 0
                or _decimal(row["market_value_usd"]) != _decimal(wire_number(units * price / rate))):
            raise ValueError
        return units, price, rate
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise ValueError("Cannot reconcile position value. Refresh the portfolio.") from exc


def positions_belong_to(account, lots):
    """Check source, broker and profile before attributing a position.

    Args:
        account: Captured account.
        lots: Positions grouped under its source ID.

    Returns:
        Whether each position belongs to the selected source and profile.
    """
    return all(
        isinstance(lot, dict) and all(lot.get(key) == account.get(key) for key in ("source_id", "broker", "profile_id"))
        for lot in lots
    )


def position_receipt_matches(account, lots):
    """Check ownership and recorded USD amounts, including unpriced holdings.

    Args:
        account: Saved account counts and subtotal.
        lots: Its captured positions.

    Returns:
        Whether the list explains the recorded subtotal and counts.
    """
    if not positions_belong_to(account, lots):
        return False
    priced = 0
    subtotal = Decimal(0)
    try:
        for lot in lots:
            if (type(lot.get("priced")) is not bool
                    or not isinstance(lot.get("symbol"), str) or not lot["symbol"].strip()):
                return False
            amount = Decimal(str(lot["market_value_usd"]))
            if not amount.is_finite() or (not lot["priced"] and amount):
                return False
            priced += int(lot["priced"])
            subtotal += amount
        counts = {"position_count": len(lots), "priced_position_count": priced,
                  "unpriced_position_count": len(lots) - priced}
        return (all(type(account.get(k)) is int and account[k] == v for k, v in counts.items())
                and subtotal == Decimal(str(account["priced_value_usd"])))
    except (KeyError, ArithmeticError, TypeError, ValueError):
        return False


def reconciled_positions(account, positions, rates):
    """Check a single account's priced lots against its saved USD subtotal.

    Args:
        account: Account totals from the same snapshot.
        positions: Only the lots belonging to this account.
        rates: Snapshot currency units per USD.

    Returns:
        Whether the count, every mark and their sum agree.
    """
    try:
        count = account["position_count"]
        if type(count) is not int or count != len(positions) or not positions_belong_to(account, positions):
            return False
        invested = _ZERO
        for position in positions:
            checked_lot(position, rates)
            invested += _decimal(position["market_value_usd"])
        return invested == _decimal(account["priced_value_usd"])
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return False


def account_balance(snapshot, account):
    """Read one confirmed balance independently of the combined value.

    Args:
        snapshot: Original account observation and captured marks.
        account: Account row from this observation.

    Returns:
        Finite USD value or None when the account cannot be valued.
    """
    try:
        if account["status"] != "ok" or not derived_balance_matches(snapshot, account):
            return None
        value = float(_decimal(account["total_usd"]))
        return value if math.isfinite(value) else None
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return None


def derived_balance_matches(snapshot, account):
    """Rebuild a holdings-derived balance from this source's saved USD marks.

    Args:
        snapshot: Captured lots and exchange rates.
        account: A single account from this capture.

    Returns:
        Whether an independently unverifiable total agrees with every holding.
        Other brokers can supply equity independently of position pricing.
    """
    broker = account.get("broker")
    if broker not in {"binance", "toss", "extraetf"}:
        return True
    try:
        lots = [row for row in snapshot["positions"] if row["source_id"] == account["source_id"]]
        if broker == "extraetf":
            metadata = account["import_metadata"]
            expected = metadata["expected_positions"]
            if (type(expected) is not int or expected != len(lots)
                    or metadata["id"] != account["source_id"]
                    or any(_decimal(row["quantity"]) < 0 for row in lots)):
                return False
        return (
            type(account["priced_position_count"]) is int and account["priced_position_count"] == len(lots)
            and type(account["unpriced_position_count"]) is int and account["unpriced_position_count"] == 0
            and (account["cash_usd"] is None and account["include_cash"] is False
                 if broker == "toss" else _decimal(account["cash_usd"]) == 0)
            and _decimal(account["total_usd"]) == _decimal(account["priced_value_usd"])
            and all(row["broker"] == broker for row in lots)
            and reconciled_positions(account, lots, snapshot["fx"]["rates"])
        )
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return False


def checked_display_rate(snapshot):
    """Reconcile the reporting currency against the captured portfolio total.

    Args:
        snapshot: Captured snapshot or a view converted to a selected currency.

    Returns:
        Reporting currency units per USD.

    Raises:
        ValueError: If the exchange rate or the translated total is inconsistent.
    """
    try:
        rate = reporting_rate(snapshot, snapshot.get("display_currency", "USD"))
        totals = snapshot["totals"]
        if (_decimal(snapshot["fx"]["rates"]["USD"]) != 1
                or _decimal(totals["display"]) != _decimal(wire_number(_decimal(totals["usd"]) * rate))):
            raise ValueError
        return rate
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise ValueError("Cannot reconcile the display currency total. Refresh the portfolio.") from exc


def _inventory(snapshot, aliases, *, unresolved=None):
    """Group lots only when identity and native unit marks agree."""
    inventory = {}
    for row in snapshot["positions"]:
        currency = row.get("price_currency") or row["currency"]
        asset = row.get("asset_type") or ""
        instrument = row.get("instrument_id") or row["symbol"]
        market = row.get("market") or ""
        # Match only validated equity aliases. Keep file identities, separate
        # accounts, currencies and instrument types distinct.
        listing = None
        if asset in {"stock", "etf"} and not row.get("instrument_id"):
            listing = listing_symbol(row)
            if listing:
                code, _, market = listing.rpartition(".")
                instrument = f"{int(code):04d}.HK" if market == "HK" else listing
        key = (aliases[row["source_id"]], instrument, market, asset, currency)
        if not listing and unresolved is not None:
            unresolved.add(key[1:])
        units, price, rate = checked_lot(row, snapshot["fx"]["rates"])
        quantity, mark, _ = inventory.get(key, (_ZERO, price, rate))
        if price != mark:
            raise ValueError("ambiguous_mark")
        inventory[key] = quantity + units, price, rate
    return inventory


def _effects(q0, p0, r0, q1, p1, r1, *, reporting_rates=None):
    common = min(abs(q0), abs(q1)).copy_sign(q0) if q0 * q1 > 0 else _ZERO
    # Reprice first at the opening FX rate, then translate at closing FX.
    base0, base1 = reporting_rates or (Decimal(1), Decimal(1))
    effects = {
        "price": common * (p1 - p0) * base0 / r0,
        "fx": common * p1 * base1 / r1 - common * p1 * base0 / r0,
        "inventory": (q1 - common) * p1 * base1 / r1 - (q0 - common) * p0 * base0 / r0,
    }
    return effects if reporting_rates else _legacy_usd(effects)


def weight_effects(before, after, symbol, opening_weight, change):
    """Reconcile a subscribed listing's weight change in percentage points.

    Args:
        before: Comparable opening snapshot with normalized subscribed positions.
        after: Comparable closing snapshot with normalized subscribed positions.
        symbol: Exact canonical listing.
        opening_weight: Signed opening weight in percentage points.
        change: Observed delta calculated from persisted market values.

    Returns:
        Four additive contributions, or None if the marks cannot reconcile.
    """
    try:
        opening, closing = (_decimal(s["totals"]["usd"]) for s in (before, after))
        accounts = {a["source_id"]: a["source_id"] for a in after["accounts"]}
        old, new = (_inventory({"positions": [p for p in s["positions"] if p["symbol"] == symbol],
                               "fx": s["fx"]}, accounts) for s in (before, after))
        result = dict.fromkeys(("price", "fx", "inventory"), _ZERO)
        empty = (_ZERO, _ZERO, Decimal(1))
        for key in old.keys() | new.keys():
            components = _effects(*old.get(key, empty), *new.get(key, empty))
            for name in result:
                result[name] += 100 * components[name + "_usd"] / closing
        result["denominator"] = opening_weight * (opening / closing - 1)
        if abs(sum(result.values()) - change) > Decimal("0.000001"):
            return None
        return {name: float(value) for name, value in result.items()}
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def contract_book(broker, positions):
    """Sum absolute and signed USD exposure without netting away offsetting tickets.

    Args:
        broker: MT5 or eToro connector key.
        positions: All normalized positions of one account.

    Returns:
        Gross and net amounts by symbol and instrument identity.

    Raises:
        ValueError: An exposure or its identity is inconsistent.
    """
    book = {}
    instruments = set()
    for row in positions:
        amount = _decimal(row["contract_exposure_usd"])
        symbol = row["symbol"]
        if (broker not in {"mt5", "etoro"} or row.get("broker") != broker or row.get("asset_type") != "contract"
                or row.get("priced") is not False or row.get("currency") != "USD"
                or _decimal(row["market_value_usd"]) != 0
                or not isinstance(symbol, str) or not symbol.strip()
                or amount * _decimal(row["quantity"]) <= 0):
            raise ValueError("invalid_contract")
        identifier = row.get("instrument_id") if broker == "etoro" else symbol
        if broker == "etoro" and (
            row.get("instrument_id_kind") != "etoro" or not isinstance(identifier, str)
            or not identifier.isascii() or not identifier.isdigit() or identifier.startswith("0")
            or identifier in instruments
        ):
            raise ValueError("invalid_contract_identity")
        instruments.add(identifier)
        gross, net = book.get((symbol, identifier), (_ZERO, _ZERO))
        book[symbol, identifier] = gross + abs(amount), net + amount
    return book


def _books(snapshot, margins):
    """Separate margin contracts from the cash instrument price bridge."""
    contracts = {key: [] for key in margins}
    ordinary = []
    for row in snapshot["positions"]:
        key = row["source_id"]
        if key in margins:
            contracts[key].append(row)
        else:
            ordinary.append(row)
    books = {key: contract_book(margins[key], rows) for key, rows in contracts.items()}
    return dict(snapshot, positions=ordinary), books


def _contract_changes(alias, broker, old, new, base0, base1):
    labels = {}
    for symbol, identifier in sorted(old.keys() | new.keys()):
        if labels.setdefault(identifier, symbol) != symbol:
            raise ValueError("contract_label_changed")
        g0, n0 = old.get((symbol, identifier), (_ZERO, _ZERO))
        g1, n1 = new.get((symbol, identifier), (_ZERO, _ZERO))
        yield dict(account=alias, broker=broker, symbol=symbol, instrument=identifier,
                   opening_gross=float(g0 * base0), closing_gross=float(g1 * base1),
                   opening_net=float(n0 * base0), closing_net=float(n1 * base1))


def _balances(snapshot):
    counts, values = Counter(), Counter()
    for row in snapshot["positions"]:
        counts[row["source_id"]] += 1
        values[row["source_id"]] += _decimal(row["market_value_usd"])
    accounts = {}
    missing_cash = False
    for account in snapshot["accounts"]:
        source = account["source_id"]
        if account.get("broker") in {"binance", "extraetf"} and not derived_balance_matches(snapshot, account):
            raise ValueError("unreconciled_holdings")
        if account.get("broker") in {"mt5", "etoro"}:
            if (not account.get("observed_account_key") or account.get("source_kind") != "connection"
                    or account["include_cash"] is not True or account["cash_usd"] is not None
                    or _decimal(account["priced_value_usd"]) != 0
                    or any(type(account[field]) is not int or account[field] != expected for field, expected in (
                        ("priced_position_count", 0), ("position_count", counts[source]),
                        ("unpriced_position_count", counts[source]),
                    ))):
                raise ValueError("incomplete_contract_book")
            missing_cash = True
            accounts[source] = _decimal(account["total_usd"]), _ZERO
            continue
        if (any(type(account[key]) is not int or account[key] != counts[source]
                for key in ("position_count", "priced_position_count") if key in account)
                or account.get("unpriced_position_count")
                or ("priced_value_usd" in account and _decimal(account["priced_value_usd"]) != values[source])):
            raise ValueError("incomplete_inventory")
        total = _decimal(account["total_usd"])
        cash = account["cash_usd"]
        if not account["include_cash"]:
            # Only excluded cash has no contribution. Missing reported cash
            # on a full account must still stop the reconciliation.
            if cash is None:
                if account.get("broker") != "toss":
                    raise ValueError("missing_cash")
                missing_cash = True
            elif _decimal(cash) != 0:
                raise ValueError("unexpected_cash")
            if account.get("broker") in {"toss", "extraetf"} and total != values[source]:
                raise ValueError("unreconciled_holdings")
            cash = _ZERO
        accounts[source] = total, _decimal(cash)
    valuation = snapshot["valuation"]
    cash_total = valuation["cash_usd"]
    if missing_cash:
        if cash_total is not None:
            raise ValueError("unexpected_cash_total")
        cash_total = valuation["identified_cash_usd"]
    for index, total in enumerate((snapshot["totals"]["usd"], cash_total)):
        if sum(row[index] for row in accounts.values()) != _decimal(total):
            raise ValueError("unreconciled_accounts")
    return accounts


def _cash_effects(first, last, opening, closing, cash_start, cash_end, base0, base1):
    """Translate the opening cash at closing rates, then change the balance."""
    old, new = first.get("reported_cash"), last.get("reported_cash")
    if (not first["include_cash"] or not isinstance(old, dict) or not old
            or not isinstance(new, dict) or old.keys() != new.keys()):
        return None
    try:
        start = end = translated = _ZERO
        for code in sorted(old):
            r0, r1 = _decimal(opening[code]), _decimal(closing[code])
            if min(r0, r1) <= 0 or (code == "USD" and (r0 != 1 or r1 != 1)):
                return None
            amount = _decimal(old[code])
            start += amount / r0
            translated += amount / r1
            end += _decimal(new[code]) / r1
        # Reject capped or otherwise non-reconciling cash. Missing legs never
        # stand for zero and cannot invalidate the already observed USD total.
        if start.quantize(Decimal("1e-8")) != cash_start or end.quantize(Decimal("1e-8")) != cash_end:
            return None
        return {"fx": float(translated * base1 - start * base0), "balance": float((end - translated) * base1)}
    except (ValueError, TypeError, ArithmeticError, KeyError):
        return None


def reporting_rate(snapshot, currency):
    """Reconcile a conversion against the FX table and saved amounts.

    Args:
        snapshot: Valuation with its original rates and translated totals.
        currency: Requested reporting currency.

    Returns:
        Currency units per USD for this observation.

    Raises:
        ValueError: The currency is missing or contradicts another saved field.
    """
    try:
        rates = snapshot["fx"]["rates"]
        rate = Decimal(1) if currency == "USD" else _decimal(rates[currency])
        if rate <= 0 or _decimal(rates.get("USD", 1)) != 1:
            raise ValueError
        if currency != "USD":
            fx = snapshot["fx"]
            alias = "usd_" + currency.lower()
            if alias in fx and _decimal(fx[alias]) != rate:
                raise ValueError
            totals = snapshot["totals"]
            fields = []
            if currency == "CNY" and "cny" in totals:
                fields.append("cny")
            if snapshot.get("display_currency") == currency:
                fields.append("display")
            if fields:
                expected = _decimal(wire_number(_decimal(totals["usd"]) * rate))
                if any(_decimal(totals[field]) != expected for field in fields):
                    raise ValueError
        return rate
    except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError) as exc:
        raise _MissingRate from exc


def unavailable_currencies(snapshot):
    """Identify saved conversions that cannot be reproduced.

    Args:
        snapshot: Observation with its original currency table and totals.

    Returns:
        Reporting currencies to omit from derived views of the observation.
    """
    fx = snapshot.get("fx") or {}
    rates = fx.get("rates") or {}
    candidates = {"CNY", "HKD", snapshot.get("display_currency")}
    unavailable = []
    for code in DISPLAY_RATE_CURRENCIES:
        if code == "USD" or (code not in candidates and code not in rates):
            continue
        try:
            reporting_rate(snapshot, code)
        except ValueError:
            unavailable.append(code)
    return unavailable


def _legacy_usd(row):
    """Keep the original USD wire format for existing consumers."""
    amounts = {"opening_gross", "closing_gross", "opening_net", "closing_net", "margin_equity",
               "price", "inventory", "fx", "cash", "residual", "opening", "closing", "change", "balance"}
    for key in sorted(amounts.intersection(row)):
        row[key + "_usd"] = row.pop(key)
    for child in (*row.get("accounts", []), *row.get("positions", []), *row.get("contract_changes", [])):
        _legacy_usd(child)
    if row.get("cash_effects"):
        _legacy_usd(row["cash_effects"])
    return row


def explain_changes(
    before: dict[str, Any], after: dict[str, Any], *, currency: str = "USD",
) -> dict[str, Any]:
    """Reconcile the balance change using two immutable observations.

    Args:
        before: Earlier stored snapshot.
        after: Later snapshot with the same sources and valuation contract.
        currency: Reporting unit using each observation’s own FX table.

    Returns:
        Price and FX effects on overlapping units, remaining inventory changes
        at their observed marks, cash change, margin equity and the unexplained balance.
        Gross and net contract exposures stay outside the value reconciliation.
        Unusable inputs produce an explicit unavailable result.
    """
    try:
        if (
            before["complete"] is not True
            or after["complete"] is not True
            or before["valuation_version"] != after["valuation_version"]
            or aware_time(before["created_at"]) >= aware_time(after["created_at"])
            or _scope(before) != _scope(after)
        ):
            return {"status": "unavailable", "reason": "incompatible_snapshots"}
        if any((s.get("fx") or {}).get("stale") is not False for s in (before, after)):
            return {"status": "unavailable", "reason": "stale_fx"}
        base0, base1 = (reporting_rate(s, currency) for s in (before, after))
        aliases = {a["source_id"]: f"account_{i}" for i, a in enumerate(after["accounts"], 1)}
        unresolved = set()
        margins = {a["source_id"]: a["broker"] for a in after["accounts"] if a.get("broker") in {"mt5", "etoro"}}
        if margins:
            environments = {a.get("environment") for a in after["accounts"] if a.get("source_kind") == "connection"}
            origins = {a.get("read_origin") for a in after["accounts"] if a.get("source_kind") == "connection"}
            if (len(environments) != 1 or not environments <= {"live", "paper"}
                    or len(origins) != 1 or not origins <= {"connector", "injected"}):
                return {"status": "unavailable", "reason": "incompatible_snapshots"}
        (first, old), (last, new) = (_books(s, margins) for s in (before, after))
        start, end = (_inventory(s, aliases, unresolved=unresolved) for s in (first, last))
        # One listing may be labelled differently across feeds. Separate
        # stable per-account marks from lots that cannot be matched even
        # within one account. Never infer a transfer from either conflict.
        keys = sorted(start.keys() | end.keys())
        classes = defaultdict(set)
        account_classes = defaultdict(set)
        for key in keys:
            alias, instrument, _, asset, _ = key
            if key[1:] not in unresolved:
                classes[instrument].add(asset)
                account_classes[alias, instrument].add(asset)
        conflicts = {symbol for symbol, types in classes.items() if len(types) > 1}
        unmatched = defaultdict(set)
        movements = {}
        opening, closing = (_balances(s) for s in (before, after))
        rows = []
        drivers = ("price", "fx", "inventory")
        by_account = {alias: dict.fromkeys(drivers, _ZERO) for alias in aliases.values()}
        for key in keys:
            alias, instrument, market, asset_type, native = key
            if key[1:] not in unresolved and len(account_classes[alias, instrument]) > 1:
                # The NAV bridge retains this amount in the account residual.
                unmatched[alias].add(instrument)
                continue
            q0, p0, r0 = start.get(key, (_ZERO, _ZERO, Decimal(1)))
            q1, p1, r1 = end.get(key, (_ZERO, _ZERO, Decimal(1)))
            effects = _effects(q0, p0, r0, q1, p1, r1, reporting_rates=(base0, base1))
            if not any(effects.values()) and q0 == q1:
                continue
            for name, amount in effects.items():
                by_account[alias][name] += amount
            rows.append(
                {
                    "account": alias,
                    "instrument": instrument,
                    "market": market,
                    "asset_type": asset_type,
                    "currency": native,
                    "opening_quantity": float(q0),
                    "closing_quantity": float(q1),
                    "opening_side": _side(q0),
                    "closing_side": _side(q1),
                    "quantity_change": float(q1 - q0),
                    "change": float(sum(effects.values())),
                    **{name: float(amount) for name, amount in effects.items()},
                }
            )
            if q0 != q1 and key[1:] not in unresolved and instrument not in conflicts:
                # One aggregated lot per account and listing. Compare signed
                # quantity moves even if the consolidated change is zero.
                movements.setdefault(key[1:], []).append(rows[-1])
        opposing = 0
        for group in movements.values():
            if len({row["quantity_change"] > 0 for row in group}) == 2:
                opposing += 1
                for row in group:
                    row["opposing_change"] = True
        accounts = []
        contract_changes = []
        margin_change = _ZERO
        prior = {a["source_id"]: a for a in before["accounts"]}
        for current in after["accounts"]:
            source = current["source_id"]
            alias = aliases[source]
            initial, cash_start = opening[source]
            final, cash_end = closing[source]
            components = by_account[alias]
            initial *= base0
            final *= base1
            if source in margins:
                contract_changes.extend(_contract_changes(alias, margins[source], old[source], new[source], base0, base1))
                margin_change += final - initial
                components.update(cash=_ZERO, residual=_ZERO)
                accounts.append(dict(account=alias, opening=float(initial), closing=float(final),
                                     change=float(final - initial), margin_equity=float(final - initial),
                                     price=None, fx=None, inventory=None, cash=None, cash_effects=None, residual=None))
                continue
            components["cash"] = cash_end * base1 - cash_start * base0
            components["residual"] = final - initial - sum(components.values())
            basis = partial_valuation_basis(current.get("broker", ""), current["include_cash"])
            accounts.append({
                "account": alias, "opening": float(initial), "closing": float(final),
                **({"unmatched_listings": sorted(unmatched[alias])} if alias in unmatched else {}),
                "change": float(final - initial),
                "cash_effects": _cash_effects(
                    prior[source], current, before["fx"]["rates"], after["fx"]["rates"], cash_start, cash_end, base0, base1,
                ),
                **{name: float(amount) for name, amount in components.items()},
                **({"valuation_basis": basis, "cash": None} if basis else {}),
            })
        sums = {key: sum(row[key] for row in by_account.values()) for key in (*drivers, "cash", "residual")}
        if len(margins) == len(accounts):
            sums = dict.fromkeys(sums, None)
        excluded = sum(a["cash"] is None for a in accounts)
        total = _decimal(after["totals"]["usd"]) * base1 - _decimal(before["totals"]["usd"]) * base0
        report = {
            "status": "ok",
            "basis": "snapshot_value_change_not_return",
            "from_id": before["snapshot_id"],
            "to_id": after["snapshot_id"],
            "from_at": before["created_at"],
            "to_at": after["created_at"],
            "change": float(total),
            **{name: float(amount) if amount is not None else None for name, amount in sums.items()},
            **({"cash_scope": "excluded", "cash": None} if excluded == len(accounts)
               else {"cash_scope": "partial"} if excluded else {}),
            **({"classification_conflicts": sorted(conflicts)} if conflicts else {}),
            **({"margin_equity": float(margin_change), "contract_changes": contract_changes} if margins else {}),
            "opposing_instruments": opposing,
            "accounts": accounts,
            "positions": sorted(rows, key=lambda row: -abs(row["change"])),
        }
        if currency == "USD":
            return _legacy_usd(report)
        return {**report, "reporting_currency": currency,
                "opening_rate_per_usd": float(base0), "closing_rate_per_usd": float(base1)}
    except _MissingRate:
        return {"status": "unavailable", "reason": "missing_fx"}
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return {"status": "unavailable", "reason": "insufficient_evidence"}
