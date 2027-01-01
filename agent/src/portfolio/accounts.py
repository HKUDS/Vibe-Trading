"""Read-only balance and invested exposure by independently funded account."""

from contextlib import closing
from collections import defaultdict
from decimal import Decimal, DecimalException
import math
import sqlite3
from typing import Any

from src.research_lab.provenance import evidence_json

from src.config.paths import get_runtime_root
from src.paper.fees import decimal, money
from src.paper.ledger import applied_flows, closing_balance, closing_marks_sql
from src.portfolio.compatibility import partial_valuation_basis, reconciled_account_value
from src.portfolio.changes import account_balance, contract_book, positions_belong_to, reconciled_positions
from src.portfolio.cash import cash_breakdown, historical_cash


def _balances(nav, cash, invested):
    if nav is None:
        return dict(nav=None, cash=None, invested=None, exposure=None)
    total = Decimal(str(nav))
    value = Decimal(str(invested)) if invested is not None else None
    return {
        "nav": float(total),
        "cash": float(cash) if cash is not None else None,
        "invested": float(value) if value is not None else None,
        "exposure": float(value / total) if value is not None and total > 0 else None,
    }


def _risk_listing(mark):
    """Use the same validated equity identity for individual and combined exposures."""
    from src.portfolio.normalization import listing_symbol

    symbol = listing_symbol(mark)
    if symbol and symbol.endswith(".HK"):
        return f"{int(symbol[:-3]):04d}.HK"
    return symbol


def _risk(nav, invested, marks, *, simulation=False):
    """Measure confirmed, netted position values without inferring leverage or cash FX."""
    if marks is None or invested is None or nav is None:
        return None
    try:
        base = decimal(nav)
        if base <= 0:
            return None
        lots = evidence_json(marks) if simulation else marks
        if not isinstance(lots, list):
            return None
        positions = defaultdict(Decimal)
        labels = {}
        for mark in lots:
            if simulation:
                # Only these identity fields were checked by closing_balance.
                symbol, currency, asset = mark["symbol"], mark["currency"], None
                value = decimal(mark["value"])
                if value != decimal(mark["qty"]) * decimal(mark["close"]) * decimal(mark.get("conversion", "1")):
                    return None
            else:
                symbol = mark.get("instrument_id") or mark["symbol"]
                currency = mark.get("price_currency") or mark["currency"]
                asset = mark.get("asset_type")
                # A spot balance is denominated in units of the asset.
                if asset in {"crypto", "stablecoin"}:
                    currency = mark["symbol"]
                value = decimal(mark["market_value_usd"])
            if not symbol or not currency:
                return None
            market = mark.get("market")
            if not simulation and asset in {"stock", "etf"} and not mark.get("instrument_id"):
                listing = _risk_listing(mark)
                if listing:
                    symbol = labels.setdefault(listing, symbol)
                    market = listing
            positions[symbol, market, asset, currency] += value
        net = sum(positions.values(), Decimal(0))
        if (money(net) if simulation else net) != decimal(invested):
            return None
        currencies = defaultdict(Decimal)
        for (*_, currency), value in positions.items():
            currencies[currency] += value
        return _exposure_ratios(base, net, positions, currencies)
    except (AttributeError, DecimalException, KeyError, TypeError, ValueError):
        return None


def _exposure_ratios(base, net, positions, currencies):
    """Normalize gross instrument amounts and independently signed net exposure."""
    gross = sum(map(abs, positions.values()), Decimal(0))
    largest = max(positions, key=lambda key: abs(positions[key])) if gross else None
    return {
        "gross": float(gross / base),
        "long": float((gross + net) / (2 * base)),
        "short": float((gross - net) / (2 * base)),
        "largest": largest[0] if largest else None,
        "largest_weight": float(abs(positions[largest]) / base) if largest else 0.0,
        "hhi": float(sum((value / gross) ** 2 for value in positions.values())) if gross else None,
        "currency_net": {ccy: float(value / base) for ccy, value in sorted(currencies.items())},
    }


def _broker_risk(snapshot, rows, by_source):
    """Net cash instruments within accounts and preserve each contract leg in gross."""
    unavailable = {"status": "unavailable"}
    accounts = snapshot["accounts"]
    ids = set(by_source)
    origin, environment = rows[0]["read_origin"], rows[0]["environment"]
    if (
        snapshot.get("complete") is not True
        or len(ids) != len(accounts)
        or ids != {a.get("source_id") for a in accounts}
        or origin not in {"connector", "injected"}
        or environment not in {"live", "paper"}
        or any(not r["risk"] or r["read_origin"] != origin or r["environment"] != environment for r in rows)
    ):
        return unavailable

    gross, net, currencies = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    counts = defaultdict(int)
    etoro_labels = {}
    try:
        base = sum(decimal(a["total_usd"]) for a in accounts)
        if base != decimal(snapshot["totals"]["usd"]):
            return unavailable
        for index, account in enumerate(accounts, 1):
            if account.get("source_kind") != "connection" or account.get("include_cash") is not True:
                return unavailable
            marks = by_source[account["source_id"]]
            broker = account["broker"]
            if broker in {"mt5", "etoro"}:
                if (not account.get("observed_account_key") or account.get("cash_usd") is not None
                        or decimal(account["priced_value_usd"]) != 0 or account["priced_position_count"] != 0
                        or account["unpriced_position_count"] != len(marks)):
                    return unavailable
                seen = set()
                for mark in marks:
                    if broker == "mt5":
                        # Terminal symbols are local to the broker's specification.
                        scope = f"MT5 · account_{index}"
                    else:
                        scope = "eToro · " + mark["instrument_id"]
                    symbol = mark["symbol"]
                    if broker == "etoro" and etoro_labels.setdefault(scope, symbol) != symbol:
                        return unavailable
                    key = (symbol, "USD", scope)
                    amount = decimal(mark["contract_exposure_usd"])
                    gross[key] += abs(amount)
                    net[key] += amount
                    seen.add(key)
                for key in seen:
                    counts[key] += 1
                continue
            if (
                not reconciled_account_value(account)
                or account.get("unpriced_position_count") != 0
                or account.get("unpriced_or_other_usd") != 0
                or account.get("priced_position_count") != account["position_count"]
            ):
                return unavailable
            amounts = defaultdict(Decimal)
            for mark in marks:
                asset = mark.get("asset_type")
                if asset in {"stock", "etf"} and not mark.get("instrument_id"):
                    symbol = _risk_listing(mark)
                    if not symbol:
                        return unavailable
                    currency = mark.get("price_currency") or mark["currency"]
                elif asset in {"crypto", "stablecoin"}:
                    symbol = currency = mark["symbol"]
                else:
                    return unavailable
                amounts[symbol, currency, ""] += decimal(mark["market_value_usd"])
            for key, value in amounts.items():
                if value:
                    counts[key] += 1
                    gross[key] += abs(value)
                    net[key] += value
                    currencies[key[1]] += value
        total = sum(net.values(), Decimal(0))
        return {
            "status": "ok", "environment": environment, "read_origin": origin,
            "account_count": len(accounts), "net": float(total / base),
            **_exposure_ratios(base, total, gross, currencies),
            **({"currency_excludes_contracts": True} if any(k[2] for k in gross) else {}),
            "positions": [
                {
                    "symbol": key[0], "currency": key[1], "accounts": counts[key],
                    **({"contract_scope": key[2]} if key[2] else {}),
                    "gross": float(gross[key] / base), "net": float(net[key] / base),
                    "long": float((gross[key] + net[key]) / (2 * base)),
                    "short": float((gross[key] - net[key]) / (2 * base)),
                }
                for key in sorted(gross, key=lambda k: (-gross[k], k))
            ],
        }
    except (DecimalException, KeyError, TypeError, ValueError):
        return unavailable


def _contract_risk(nav, positions, broker):
    """Sum absolute ticket notionals by symbol without netting away hedges."""
    try:
        base = decimal(nav)
        if base <= 0:
            return None
        by_symbol = defaultdict(Decimal)
        net = Decimal(0)
        for key, (gross, signed) in contract_book(broker, positions).items():
            by_symbol[key] = gross
            net += signed
        return _exposure_ratios(base, net, by_symbol, {})
    except (DecimalException, KeyError, TypeError, ValueError):
        return None


def _comparisons(db, records, history, limit):
    """Keep only matched performance summaries, without journal IDs or order data."""
    ids = [row["id"] for row in records if row["shadow"]]
    if not ids:
        return {}
    from src.paper.ledger import Ledger
    from src.personal.comparison import compare
    from src.personal.store import store

    results = {}
    ledger = Ledger(db, readonly=True)
    try:
        with store(readonly=True) as sources:
            sources.execute("BEGIN")
            for aid in ids:
                try:
                    points = history[aid]
                    marks = {} if 0 < len(points) < limit else None
                    report = compare(ledger, aid, sources=sources, marks=marks)
                    if not report:
                        continue
                    anchor = report["anchor"]
                    if marks and anchor in marks and anchor < points[0]["at"]:
                        points.insert(0, {"at": anchor, "nav": float(marks[anchor][1])})
                    last = report["curve"][-1] if report["curve"] else {}
                    results[aid] = {
                        "anchor": report["anchor"],
                        "opening_basis": report["opening_basis"], "activity_source": report["activity_source"],
                        "through": report["through"],
                        "stopped": report["stopped"],
                        "reason": report["reason"],
                        **({"evidence_break": report["evidence_break"]} if "evidence_break" in report else {}),
                        "real": last.get("real"),
                        "paper": last.get("paper"),
                        "difference_pp": report["difference_pp"],
                        **({"first_late_decision": report["first_late_decision"]} if "first_late_decision" in report else {}),
                        **{k: report[k] for k in ("real_periods", "paper_periods") if k in report},
                        "deviations": report.get("deviations"),
                        "executions": report.get("executions"),
                        "attribution": report.get("attribution"),
                        **({"latest_gap": last["session_gap"]} if "session_gap" in last else {}),
                        "risk": report.get("risk"),
                    }
                except (KeyError, TypeError, ValueError, ArithmeticError, sqlite3.Error):
                    continue
    except sqlite3.Error:
        return {}
    return results


def _simulation_point(row, account):
    """Suppress unreconciled valuations without discarding other accounts."""
    point = {"at": row["date"], "nav": None}
    try:
        if row.get("invalid_flow"):
            raise ValueError("Invalid Shadow transfer")
        if account["shadow"] and row["flow"] is not None:
            point["flow"] = float(decimal(row["flow"]))
            if not math.isfinite(point["flow"]):
                raise ValueError("Invalid Shadow transfer")
        if row["provisional"] or row["hindsight"]:
            return point
        nav, cash, invested = closing_balance(
            row, base=account["base_currency"], disclosure=point, exact_marks=bool(account["shadow"]),
        )
        if account["shadow"] and invested != decimal(row["market_value_base"]):
            point["invested"] = float(invested)
        point["nav"] = float(nav)
        point.update(historical_cash(cash, account["base_currency"], row["fx"], paper_close=row["date"]))
    except (ValueError, TypeError, ArithmeticError):
        return {"at": row["date"], "nav": None, "invalid": True}
    return point


def _simulation_history(db, records, limit):
    """Keep pending marks as gaps and identify applied Shadow transfers."""
    from src.paper.binding import account_closes

    has_pending = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_pending'").fetchone()
    has_flows = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shadow_flows'").fetchone()
    has_versions = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_versions'").fetchone()
    marks = closing_marks_sql(db)
    isolation = "isolation_level" if any(row[1] == "isolation_level" for row in db.execute("PRAGMA table_info(nav)")) else "NULL"
    result = {}
    for record in records:
        aid = record["id"]
        # The opening transfer can commit before either closing table
        # has a row. Bound each input separately before merging by date.
        flows = {}
        if has_flows and record["shadow"]:
            flows = applied_flows(db, aid, limit=limit)
        expected, bound = account_closes(db, aid, limit) if has_versions else (set(), None)
        rows = db.execute(
            f"""SELECT date, nav_base, cash_base, market_value_base, fx, hindsight, provisional, {isolation} AS level,
                      {marks} AS closing_marks
               FROM nav n WHERE account_id=? ORDER BY date DESC LIMIT ?""", (aid, limit)
        )
        points = {
            row["date"]: _simulation_point(
                dict(row, flow=flows.get(row["date"]), invalid_flow=flows.get(row["date"], 0) is None), record,
            )
            for row in rows if row["date"] not in expected or row["level"] is not None
        }
        if bound is not None:
            for day in points:
                if day > bound and points[day]["nav"] is not None:
                    points[day] = {"at": day, "nav": None, "invalid": True}
        gaps = (flows.keys() | expected) - points.keys()
        if has_pending:
            gaps.update(row["date"] for row in db.execute(
                "SELECT date FROM nav_pending WHERE account_id=? ORDER BY date DESC LIMIT ?", (aid, limit)
            ))
        for day in gaps:
            points[day] = _simulation_point({
                "date": day, "provisional": True, "flow": flows.get(day), "invalid_flow": flows.get(day, 0) is None,
            }, record)
        result[record["id"]] = [points[day] for day in sorted(points)[-limit:]]
    return result


def _simulations(limit):
    """Read the last recorded closing valuation without running settlement."""
    path = get_runtime_root() / "paper" / "paper.db"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        # A read of a pre-upgrade ledger must never run schema migrations.
        db.execute("BEGIN")
        marks = closing_marks_sql(db)
        records = db.execute(
            f"""SELECT {marks} AS marks, a.id, a.label, a.base_currency, n.date, n.nav_base, n.cash_base, n.fx,
                      n.market_value_base, n.hindsight, n.provisional, s.account_id AS shadow
               FROM accounts a LEFT JOIN shadow_links s ON s.account_id=a.id
               LEFT JOIN nav n ON n.account_id=a.id AND n.date=(
                   SELECT max(date) FROM nav WHERE account_id=a.id)
               WHERE a.hidden=0 ORDER BY a.created_at DESC,a.id"""
        ).fetchall()
        history = _simulation_history(db, records, limit)
        comparisons = _comparisons(db, records, history, limit)
    rows = []
    for r in records:
        points = history[r["id"]]
        latest = points[-1] if points else None
        valid = latest is not None and latest["at"] == r["date"] and latest["nav"] is not None
        nav = latest["nav"] if valid else None
        invested = latest.get("invested", r["market_value_base"]) if valid else None
        rows.append(
            {
                "environment": "shadow" if r["shadow"] else "paper",
                "paper_id": r["id"],
                "history": points,
                **({"comparison": comparisons.get(r["id"])} if r["shadow"] else {}),
                "label": r["label"],
                "currency": r["base_currency"],
                "as_of": latest["at"] if latest else None,
                "status": "ok" if valid else "error" if latest and latest.get("invalid") else "pending",
                **({"dividend_receivable": latest["dividend_receivable"]}
                   if valid and "dividend_receivable" in latest else {}),
                "cash_breakdown": cash_breakdown(r["cash_base"], r["base_currency"], r["fx"],
                                                 paper_close=r["date"]) if valid else None,
                "risk": _risk(nav, r["market_value_base"], r["marks"], simulation=True) if valid else None,
                **_balances(nav, r["cash_base"], invested),
            }
        )
    return rows


def account_overview(
    snapshot: dict[str, Any] | None, *, anonymize: bool = False, store=None, paged_history: bool = False,
) -> dict[str, Any]:
    """Compare balances without combining live and simulated capital.

    Args:
        snapshot: Authorized broker snapshot, or None for simulation-only use.
        anonymize: Strip labels and account identifiers for model consumption.
        paged_history: Return account-tagged observations separately for pagination.
        store: Optional broker history store, scoped to the authorized endpoint.

    Returns:
        Independently dated account rows in their stated reporting currencies.
        An unreadable paper store is surfaced separately from an empty ledger.
    """
    rows = []
    limit = 90
    history = store.account_history(snapshot, limit) if snapshot and store else {}
    by_source = defaultdict(list)
    for position in (snapshot or {}).get("positions", []):
        by_source[position.get("source_id")].append(position)
    for account in (snapshot or {}).get("accounts", []):
        readable = account_balance(snapshot, account) is not None
        stale = readable and snapshot.get("fx", {}).get("stale") is not False
        valid = readable and not stale
        basis = partial_valuation_basis(account["broker"], account.get("include_cash", True))
        margin = account["broker"] in {"mt5", "etoro"}
        covered = not margin and not account.get("unpriced_position_count") and not account.get("unpriced_or_other_usd")
        positions = by_source[account.get("source_id")]
        if valid and covered:
            covered = reconciled_positions(account, positions, snapshot["fx"].get("rates"))
            # The unpriced subtotal is floored at zero. A negative gap
            # also invalidates ratios based on a full account's NAV.
            if not basis:
                covered = covered and reconciled_account_value(account)
        measured = (
            valid
            and not basis
            and (covered or (margin and positions_belong_to(account, positions)))
            and bool(account.get("source_id"))
            and account.get("position_count") == len(positions)
        )
        rows.append(
            {
                "history": history.get(account.get("source_id"), []),
                "cash_breakdown": cash_breakdown(account.get("cash_usd"), "USD", (account, snapshot.get("fx", {})))
                if valid and not margin and not basis else None,
                "risk": (_contract_risk(account.get("total_usd"), positions, account["broker"]) if margin else
                         _risk(account.get("total_usd"), account.get("priced_value_usd"), positions))
                if measured
                else None,
                "environment": account.get("environment", "unknown"),
                "read_origin": account.get("read_origin", "unknown"),
                "label": account["label"],
                "currency": "USD",
                "as_of": (account.get("import_metadata") or {}).get("source_mtime") or snapshot["created_at"],
                "status": "ok" if valid else "error",
                **({"failure_kind": "stale_fx"} if stale else {}),
                **({"failure_kind": "configuration"} if account.get("failure_kind") == "configuration" else {}),
                **({
                    "valuation_basis": basis,
                    "included_value": account.get("total_usd") if valid else None,
                    "invested": account.get("priced_value_usd") if valid and covered else None,
                    "nav": None, "cash": None, "exposure": None,
                } if basis else _balances(
                    account.get("total_usd") if valid else None,
                    None if margin or not account.get("include_cash") else account.get("cash_usd"),
                    account.get("priced_value_usd") if covered else None,
                )),
            }
        )
    risk = _broker_risk(snapshot, rows, by_source) if len(rows) > 1 else None
    try:
        rows.extend(_simulations(limit))
        paper_status = "ok"
    except sqlite3.Error:
        paper_status = "unavailable"
    observations = []
    for index, row in enumerate(rows, 1):
        if anonymize:
            row.pop("paper_id", None)
            row["label"] = f"account_{index}"
        if paged_history:
            points = row.pop("history")
            row["history_observations"] = len(points)
            observations.extend(
                {**point, "account": row["label"], "environment": row["environment"], "currency": row["currency"]}
                for point in points
            )
        elif anonymize:
            row["history"] = row["history"][-5:]
    return {
        "snapshot_id": (snapshot or {}).get("snapshot_id"),
        **({"broker_risk": risk} if risk else {}),
        "paper_status": paper_status,
        **({"history": observations} if paged_history else {}),
        "accounts": rows,
    }
