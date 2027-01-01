"""Forward-only linkage of real observations to one independently executed paper account."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import re
import zlib

from src.research_lab.provenance import evidence_json

from src.config.paths import get_runtime_root
from src.paper.binding import Binding
from src.paper.calendar import local_day, next_session, session
from src.paper.fees import calculate, decimal, money
from src.paper.ledger import checked_decision, closing_balance, encode, pending_dates, timestamp
from src.paper.prices import _CURRENCIES, last_completed_day, lookup
from src.personal.settlement import dividend_only_credit, journal_flow, verify_settlement
from src.paper.strategy import load_run

from .portfolio import opening_positions
from .store import get_study, store, study_with_history
from .validation import strategy_for


@dataclass
class _Mirror:
    row: object
    binding: Binding
    marks: dict
    inherited: dict
    current: object
    reconciliation: str | None = None
    captured_at: str | None = None
    account_pin: str | None = None
    broker_pin: str | None = None

    @property
    def evidence(self):
        return {
            "opening_journal_version": self.current["version"],
            **({"opening_proof": _opening_proof(self.reconciliation, self.account_pin, self.broker_pin)} if self.account_pin else {}),
            **({"portfolio_digest": self.reconciliation, "portfolio_captured_at": self.captured_at}
               if self.reconciliation else {}),
        }

    @property
    def identity(self):
        # Keep the stable account fingerprint private to the creation request.
        pin = self.evidence
        if self.account_pin:
            pin["account_pin"] = self.account_pin
        if self.broker_pin:
            pin["broker_pin"] = self.broker_pin
        return [self.row["source_id"], self.row["version"], self.binding.identity, pin]

    def apply(self, ledger, aid, now):
        self.binding.apply(ledger, aid, now)
        db = ledger.connection
        account = ledger.account(aid)
        positions = []
        for symbol, pos in self.marks["positions"].items():
            qty = pos["qty"]
            positions.append({"symbol": symbol, "qty": qty, "avg_cost": pos["avg_cost"]})
            db.execute(
                """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                          VALUES(?,?,?,?,?,?,?)""",
                (aid, symbol, self.row["market"], account["base_currency"], qty, pos["avg_cost"], qty),
            )
        state = {"cash": {account["base_currency"]: self.marks["cash"]}, "positions": positions}
        db.execute("UPDATE accounts SET initial_state=? WHERE id=?", (encode(state), aid))
        db.execute(
            "INSERT INTO personal_state VALUES(?,?,?)",
            (aid, account["binding_id"], encode({"active": self.inherited, "tokens": 0})),
        )
        db.execute(
            "INSERT INTO shadow_links VALUES(?,?,?,?,?,?,NULL,NULL)",
            (
                aid,
                self.row["source_id"],
                self.row["version"],
                self.current["through"],
                timestamp(now),
                self.current["version"],
            ),
        )
        ledger.event(
            aid,
            now,
            "shadow",
            "tracking_started",
            {"anchor": self.current["through"], "version": self.row["version"], "positions": len(positions),
             **self.evidence},
        )


def _inventory(model, history, marks, actions=None):
    inherited = {}
    for symbol, pos in marks["positions"].items():
        if symbol not in model["universe"] or not pos.get("opened"):
            raise ValueError("missing_inherited_position_history")
        high = 0
        age = -1
        for day, entry in history.items():
            if day < pos["opened"] or symbol not in entry["positions"]:
                continue
            age += 1
            terms = (actions or {}).get(day, {}).get(symbol)
            if terms:
                high /= float(terms["ratio"])
            line = entry["positions"][symbol]
            high = max(high, line["value"] / line["qty"])
        if not high or age < 0:
            raise ValueError("missing_inherited_position_history")
        inherited[symbol] = {"age": age, "high": high}
    return inherited


def _creation_identity(request):
    """Decode the original Shadow setup, independent of later strategy switches."""
    try:
        fields = evidence_json(request)
        identity = fields[6]
    except (ValueError, IndexError, KeyError, TypeError, RecursionError):
        return None
    return identity if isinstance(identity, list) and len(identity) in (3, 4) else None


def _account_pin(account):
    return sha256(encode(["shadow-account-v1", account["binding_key"], account["observed_account_key"]]).encode()).hexdigest()


def _opening_proof(snapshot_pin, account_pin, broker_pin=None):
    """Bind the private pin to this opening without publishing a reusable identifier."""
    fields = [snapshot_pin, account_pin]
    if broker_pin is not None:
        fields.append(broker_pin)
    return sha256(encode(fields).encode()).hexdigest()


def _valid_opening_pin(pin, event):
    if "broker_pin" in pin and (not isinstance(pin["broker_pin"], str) or not re.fullmatch("[a-f0-9]{64}", pin["broker_pin"])):
        return False
    if not any(key in pin or key in event for key in ("account_pin", "broker_pin", "opening_proof")):
        return True  # Pre-upgrade openings have no account-level identity.
    if not all(isinstance(pin.get(key), str) and re.fullmatch("[a-f0-9]{64}", pin[key])
               for key in ("account_pin", "portfolio_digest")):
        return False
    return (event.get("portfolio_digest") == pin["portfolio_digest"]
            and event.get("opening_proof") == pin.get("opening_proof")
            == _opening_proof(pin["portfolio_digest"], pin["account_pin"], pin.get("broker_pin")))


def _opening_basis(db, link, starts, sources, row, daily):
    """Only claim a past check when the creation request and opening event agree."""
    if len(starts) != 1 or not isinstance(starts[0], dict):
        return "unknown"
    event = starts[0]
    request = db.execute(
        "SELECT request_hash FROM requests WHERE kind='create' AND account_id=?", (link["account_id"],)
    ).fetchone()
    identity = _creation_identity(request[0]) if request else None
    if (not identity or len(identity) != 4 or not isinstance(identity[3], dict)
            or identity[:2] != [link["source_id"], event.get("version")] or event.get("anchor") != link["anchor"]):
        return "unknown"
    if not _valid_opening_pin(identity[3], event):
        return "unknown"
    pin = dict(identity[3])
    pin.pop("account_pin", None)
    pin.pop("broker_pin", None)
    if not pin.get("opening_journal_version") or any(event.get(k) != v for k, v in pin.items()):
        return "unknown"
    # Journal updates may advance the comparison. The opening version must
    # still exist, pass the import checksum and agree on the anchor balances.
    version = pin["opening_journal_version"]
    try:
        opening = row if version == row["version"] else get_study(sources, link["source_id"], version)
        if opening["through"] != link["anchor"] or opening["market"] != row["market"]:
            return "unknown"
        if opening is not row and json.loads(opening["daily"])[link["anchor"]] != daily[link["anchor"]]:
            return "unknown"
    except (KeyError, ValueError, TypeError):
        return "unknown"
    if not pin.get("portfolio_digest"):
        return "unknown" if event.get("portfolio_digest") else "journal"
    try:
        captured = datetime.fromisoformat(pin["portfolio_captured_at"])
        if captured.tzinfo and captured <= datetime.fromisoformat(link["opened"]):
            return "portfolio_snapshot"
    except (KeyError, TypeError, ValueError):
        pass
    return "unknown"


def track(
    ledger,
    source_id,
    version,
    label,
    request_id,
    now,
    *,
    metadata=lookup,
    deadline=None,
    portfolio=None,
    broker_pin=None,
    anchor_version=None,
    automatic=None,
):
    """Copy the last reconciled balance once and start an independent simulation.

    Args:
        ledger: Paper store.
        source_id: Observed real source.
        version: Accepted, user-selected version from the same source.
        label: Display label.
        request_id: Stable creation identifier.
        now: Server time.
        metadata: Market metadata resolver.
        anchor_version: Latest snapshot observed by the caller.
        automatic: Opt into automatic settlement for a new account. Omitted on legacy retries.
        broker_pin: Private broker overlap key from the authorized snapshot.
        portfolio: Optional persisted snapshot and selected source for reconciliation.
        deadline: Optional market budget.

    Returns:
        New or previously created account ID.

    Raises:
        ValueError: Missing evidence, unavailable balance or modified rules.
    """
    reconciliation = None
    if portfolio:
        snapshot, selected = portfolio
        if not snapshot or not snapshot.get("snapshot_id"):
            raise ValueError("portfolio_snapshot_unavailable")
        reconciliation = sha256(encode([snapshot["snapshot_id"], selected]).encode()).hexdigest()
    previous = ledger.connection.execute(
        """SELECT a.id,a.label,l.source_id,r.request_hash FROM requests r
        JOIN accounts a ON a.id=r.account_id LEFT JOIN shadow_links l ON a.id=l.account_id
        WHERE r.kind='create' AND r.request_id=?""",
        (request_id,),
    ).fetchone()
    if previous:
        identity = _creation_identity(previous["request_hash"])
        if automatic is not None and identity:
            requested = evidence_json(previous["request_hash"])[-1] != "manual"
            if automatic != requested:
                raise ValueError("request_id_conflict")
        if (not identity or previous["label"] != label or previous["source_id"] != source_id
                or identity[:2] != [source_id, version]):
            raise ValueError("request_id_conflict")
        event = ledger.connection.execute(
            "SELECT detail FROM events WHERE account_id=? AND kind='shadow' AND code='tracking_started'",
            (previous["id"],),
        ).fetchone()
        original = evidence_json(event[0]) if event else {}
        pin = identity[3] if len(identity) == 4 else None
        if isinstance(pin, dict):
            if not _valid_opening_pin(pin, original):
                raise ValueError("request_id_conflict")
            if "account_pin" in pin:
                pin = dict(pin)
                expected = pin.pop("account_pin")
                if pin.pop("broker_pin", None) != broker_pin:
                    raise ValueError("request_id_conflict")
                accounts = [a for a in snapshot["accounts"] if a.get("source_id") == selected] if portfolio else []
                if (len(accounts) != 1 or not accounts[0].get("binding_key")
                        or not accounts[0].get("observed_account_key") or _account_pin(accounts[0]) != expected):
                    raise ValueError("request_id_conflict")
            if (any(original.get(k) != v for k, v in pin.items())
                    or (anchor_version and anchor_version != pin.get("opening_journal_version"))):
                raise ValueError("request_id_conflict")
            pin = pin.get("portfolio_digest")
        if original.get("portfolio_digest") != reconciliation or pin != reconciliation:
            raise ValueError("request_id_conflict")
        return previous["id"]
    if not (get_runtime_root() / "shadow" / "sources.db").exists():
        raise KeyError("personal_source_not_found")
    with store(readonly=True) as db:
        current = get_study(db, source_id)
        if anchor_version and current["version"] != anchor_version:
            raise ValueError("refresh_real_snapshot")
        row = get_study(db, source_id, version)
    model = json.loads(row["report"])["model"]
    if not model:
        raise ValueError("unverified_strategy")
    market = row["market"]
    anchor = date.fromisoformat(current["through"])
    today = local_day(market, now)
    current_session = session(market, today)
    if current_session and current_session.commitment <= now < current_session.closes:
        raise ValueError("wait_for_completed_snapshot")
    first = next_session(market, anchor + timedelta(days=1))
    if first.day <= last_completed_day(market, now) or first.commitment <= now:
        raise ValueError("refresh_real_snapshot")
    history = json.loads(current["daily"])
    marks = history[anchor.isoformat()]
    if marks["nav"] <= 0 or decimal(marks["cash"]) < 0:
        raise ValueError("unsupported_opening_balance")
    account_pin = _check_portfolio(*portfolio, market, anchor, marks, now) if portfolio else None
    inherited = _inventory(model, history, marks, json.loads(current["inputs"]).get("actions"))
    strategy = load_run(row["run_id"])
    cfg = strategy.config
    from .store import restore_history

    original, _ = restore_history(row)
    expected = strategy_for(
        model,
        original[model["benchmark"]].index[0].date().isoformat(),
        row["through"],
        json.loads(row["daily"])[row["through"]]["nav"],
    )
    if strategy.digest != expected.digest:
        raise ValueError("personal_version_modified")
    instruments = tuple(metadata(s, market, deadline) for s in cfg["codes"])
    ccy = _CURRENCIES[market]
    if any(i.currency != ccy or i.market != market for i in instruments):
        raise ValueError("journal_currency_invalid")
    binding = Binding(strategy, row["run_id"], instruments, "builtin", first.day, {})
    opening = _Mirror(row, binding, marks, inherited, current, reconciliation,
                      portfolio[0]["created_at"] if portfolio else None, account_pin, broker_pin)
    return ledger.create(label, ccy, marks["cash"], now, request_id=request_id,
                         opening=opening, automatic=automatic is True)


def sync(ledger, aid, now):
    """Import external flows only. Late corrections stop comparability.

    Args:
        ledger: Paper database.
        aid: Account to refresh.
        now: Server timestamp for diagnostics.
    """
    link = ledger.connection.execute("SELECT * FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
    if not link or link["ended"] or link["boundary"]:
        return
    with store(readonly=True) as db:
        row = get_study(db, link["source_id"])
        if row["version"] == link["last_source"]:
            return
        daily = json.loads(row["daily"])
        # Verify the full bundle before any transfer reaches the simulator.
        _restore_balances(db, row, daily, link["anchor"])
    with ledger.transaction() as db:
        account = ledger.account(aid)
        cursor = datetime.fromisoformat(account["cursor_utc"])
        for day, obs in sorted(daily.items()):
            if day <= link["anchor"] or not (obs["exact_flow"] or obs.get("transfers")):
                continue
            if db.execute("SELECT 1 FROM shadow_flows WHERE account_id=? AND day=?", (aid, day)).fetchone():
                continue
            if session(row["market"], date.fromisoformat(day)).opens < cursor:
                db.execute("UPDATE shadow_links SET boundary=? WHERE account_id=?", (day, aid))
                ledger.event(aid, now, "shadow", "late_cashflow", {"day": day})
                break
            if obs.get("transfers"):
                db.execute(
                    "INSERT INTO shadow_assets VALUES(?,?,?,?)",
                    (aid, day, obs["cash_flow"], encode(obs["transfers"])),
                )
            db.execute(
                "INSERT INTO shadow_flows(account_id,day,amount) VALUES(?,?,?)", (aid, day, str(obs["flow"]))
            )
        db.execute("UPDATE shadow_links SET last_source=? WHERE account_id=?", (row["version"], aid))
        ledger.bump(aid)


_COVERAGE_TERMS = ("real_gross", "paper_gross", "real_matched", "paper_matched",
                   "buy_effect", "sell_effect", "buy_matches", "sell_matches")


def _coverage_summary(values):
    """Measure overlap against each book's gross turnover, without mixing share units."""
    if not (values["real_gross"] or values["paper_gross"]):
        return {}
    coverage = {}
    for book in ("real", "paper"):
        gross, matched = values[f"{book}_gross"], values[f"{book}_matched"]
        coverage[book] = dict(gross=float(gross), matched=float(matched),
                              ratio=float(matched / gross) if gross else None)
    for side in ("buy", "sell"):
        coverage[f"{side}_effect"] = float(values[f"{side}_effect"]) if values[f"{side}_matches"] else None
    return {"execution_coverage": coverage}


def _execution_comparison(records, fills, *, coverage=None):
    """Compare gross units per side without exposing journal or order details."""
    def grouped(rows, date_key):
        totals, amounts = {}, {}
        for row in rows:
            side = row["side"]
            if side == "dividend":
                continue
            day = row[date_key][:10]
            sides = totals.setdefault((day, row["symbol"]), {})
            sides[side] = sides.get(side, 0) + row["qty"]
            key = (day, row["symbol"]), side
            amounts[key] = amounts.get(key, 0) + decimal(row["price"]) * row["qty"]
        return totals, amounts

    real, actual = grouped(records, "when")
    paper, simulated = grouped(fills, "session_date")
    # Single-market Shadow accounts settle in the journal currency. Allocate
    # each side's VWAP only to overlapping units, independent of fill order.
    matched = actual.keys() & simulated.keys()
    effect = decimal(0)
    if coverage is not None:
        coverage["real_gross"] += sum(actual.values())
        coverage["paper_gross"] += sum(simulated.values())
    for key, side in sorted(matched):
        n, m = real[key][side], paper[key][side]
        overlap = min(n, m)
        # Preserve the exact gross on fully matched sides, even for recurring VWAPs.
        a, b = actual[key, side], simulated[key, side]
        real_amount = a if n == overlap else a * overlap / n
        paper_amount = b if m == overlap else b * overlap / m
        contribution = real_amount - paper_amount if side == "buy" else paper_amount - real_amount
        effect += contribution
        if coverage is not None:
            coverage["real_matched"] += real_amount
            coverage["paper_matched"] += paper_amount
            coverage[f"{side}_effect"] += contribution
            coverage[f"{side}_matches"] += 1
    buys = [{key for key, sides in book.items() if "buy" in sides} for book in (real, paper)]
    deviations = {
        "real_only": len(buys[0] - buys[1]),
        "paper_only": len(buys[1] - buys[0]),
        "same_day": len(buys[0] & buys[1]),
    }
    counts = {
        "real_only": len(real.keys() - paper.keys()),
        "paper_only": len(paper.keys() - real.keys()),
        "different_sides": 0,
        "different_units": 0,
        "same_units": 0,
    }
    for key in real.keys() & paper.keys():
        if real[key].keys() != paper[key].keys():
            counts["different_sides"] += 1
        elif real[key] != paper[key]:
            counts["different_units"] += 1
        else:
            counts["same_units"] += 1
    return deviations, counts, len(matched), effect


def _trade_cash(rows):
    """Signed pre-fee cash for executions only, excluding external transfers."""
    return sum(
        (decimal(r["price"]) * r["qty"] * (1 if r["side"] == "sell" else -1)
         for r in rows if r["side"] in {"buy", "sell"}),
        decimal(0),
    )


def _corporate_cash(db, aid, market, anchor, through, *, credits=None, invalid=None, splits=None, paid=None):
    """Separate income at entitlement from cash made available on payment."""
    dividends = fractions = decimal(0)
    outstanding = {}
    for event in db.execute(
        """SELECT instant,code,detail FROM events WHERE account_id=? AND kind='corporate'
           AND code IN ('ex_date','fractional_cash','dividend_paid') ORDER BY instant,id""", (aid,),
    ):
        day = local_day(market, datetime.fromisoformat(event["instant"])).isoformat()
        if not anchor < day <= through:
            continue
        code = event["code"]
        try:
            detail = json.loads(event["detail"])
            amount = decimal(detail["dividend" if code == "ex_date" else "amount"])
            if amount < 0 or money(amount) != amount:
                raise ValueError("ledger_evidence_break")
            if code == "ex_date":
                symbol, ratio = detail["symbol"], decimal(detail["ratio"])
                if ratio <= 0 or (splits is not None and symbol in splits[day]):
                    raise ValueError("ledger_evidence_break")
                if splits is not None:
                    splits[day][symbol] = ratio
                # Legacy events credited cash immediately. New events record
                # a receivable, including when it settles later the same open.
                if "receivable" in detail:
                    if decimal(detail["receivable"]) != amount or (day, symbol) in outstanding:
                        raise ValueError("ledger_evidence_break")
                    outstanding[day, symbol] = amount
            elif code == "dividend_paid":
                key = (detail["ex_date"], detail["symbol"])
                if (detail["currency"] != _CURRENCIES[market] or key[0] > day
                        or outstanding.get(key) != amount):
                    raise ValueError("ledger_evidence_break")
                del outstanding[key]
        except (KeyError, ValueError, TypeError, ArithmeticError):
            if invalid is None:
                raise
            invalid.add(day)
            continue
        if code == "fractional_cash":
            fractions += amount
            if credits is not None:
                credits[day]["fractional_cash"] += amount
        else:
            if credits is not None:
                credits[day]["dividend_effect"] += amount if code == "ex_date" else 0
            if code == "dividend_paid" or "receivable" not in detail:
                dividends += amount
                if paid is not None:
                    paid[day] += amount
    return dividends, fractions


_GAP_TERMS = ("fees_saved", "price_effect", "unmatched_cash", "dividend_effect", "fractional_cash", "position_change")


def _trade_effects(records, fills, effect):
    """Cash differences excluding deposits, transfers and Shadow corporate credits."""
    return {
        "fees_saved": sum(decimal(r["fee"]) for r in records) - sum(decimal(r["fee"]) for r in fills),
        "price_effect": effect,
        "unmatched_cash": _trade_cash(fills) - _trade_cash(records) - effect,
        "dividend_effect": -sum(decimal(r["amount"]) for r in records if r["side"] == "dividend"),
    }


def _gap_history(anchor, curve, daily, paper, records, fills, credits, *, activity=None):
    """Accumulate local terms so any two shared closes can be differenced."""
    real, simulated = defaultdict(list), defaultdict(list)
    for record in records:
        real[record["when"][:10]].append(record)
    for fill in fills:
        simulated[fill["session_date"]].append(fill)
    totals = dict.fromkeys(_GAP_TERMS + _COVERAGE_TERMS, decimal(0))
    totals["matched_sides"] = 0
    history = {anchor: totals.copy()}
    closes = {point["date"] for point in curve}
    for day in sorted(closes | real.keys() | simulated.keys() | credits.keys()):
        if day in real or day in simulated:
            buys, executions, count, effect = _execution_comparison(real[day], simulated[day], coverage=totals)
            if activity is not None:
                activity[day] = (buys, executions)
            totals["matched_sides"] += count
            for key, value in _trade_effects(real[day], simulated[day], effect).items():
                totals[key] += value
        for key, amount in credits.get(day, {}).items():
            totals[key] += amount
        if day in closes:
            totals["position_change"] = decimal(paper[day]["market_value_base"]) - decimal(daily[day]["value"])
            history[day] = totals.copy()
    return history


def _dividend_breakdown(earned, paid, outstanding, effect):
    """Describe the dividend term without adding settlement to the gain."""
    if not (earned or paid or outstanding or effect):
        return {}
    return {"dividends": {"earned": float(earned), "paid": float(paid), "outstanding": float(outstanding),
                          "journal": float(earned - effect)}}


def _session_gaps(anchor, curve, history, daily, paper, activity, credits, paid):
    """Bridge each shared close from the preceding verified gap in local currency."""
    all_buys, all_executions = Counter(), Counter()
    empty = _execution_comparison([], [])[:2]
    previous = history[anchor]
    opening = outstanding = earned_total = paid_total = decimal(0)
    for point in curve:
        day = point["date"]
        current = history[day]
        buys, executions = activity.get(day, empty)
        all_buys.update(buys)
        all_executions.update(executions)
        terms = {name: current[name] - previous[name] for name in _GAP_TERMS}
        matched = current["matched_sides"] - previous["matched_sides"]
        closing = decimal(paper[day]["nav_base"]) - decimal(daily[day]["nav"])
        change = closing - opening
        earned = credits.get(day, {}).get("dividend_effect", 0)
        earned_total += earned
        paid_total += paid[day]
        outstanding = earned_total - paid_total
        point["session_gap"] = {
            **_coverage_summary({key: current[key] - previous[key] for key in _COVERAGE_TERMS}),
            **_dividend_breakdown(earned, paid[day], outstanding, terms["dividend_effect"]),
            "deviations": buys, "executions": executions,
            **{key: float(value) for key, value in terms.items()},
            "opening_gap": float(opening), "gap": float(closing), "change": float(change),
            "matched_sides": matched,
            "price_effect": float(terms["price_effect"]) if matched else None,
            "unexplained": float(change - sum(terms.values())),
        }
        previous, opening = current, closing
    breakdown = _dividend_breakdown(earned_total, paid_total, outstanding, previous["dividend_effect"])
    return dict(all_buys), dict(all_executions), breakdown


def _transfer_events(db, aid, market):
    """Index actual postings independently of the planned movements."""
    events = defaultdict(lambda: defaultdict(list))
    for instant, code, detail in db.execute(
        """SELECT instant,code,detail FROM events WHERE account_id=? AND kind='shadow'
           AND code IN ('external_flow','asset_transfer') ORDER BY instant,id""", (aid,),
    ):
        day = local_day(market, datetime.fromisoformat(instant)).isoformat()
        events[day][code].append((instant, detail))
    return events


def verify_shadow_queue(db, aid, days):
    """Check upcoming transfers and retry receipts inside the settlement transaction.

    Args:
        db: Locked Paper ledger.
        aid: Account being settled.
        days: Opening session dates in the current batch.

    Raises:
        ValueError: The queue or a prior posting contradicts the pinned journal.
    """
    if not days:
        return
    link = db.execute("SELECT * FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
    if not link:
        return
    days = {day for day in days if day > link["anchor"]}
    if not days:
        return
    with store(readonly=True) as sources:
        row = get_study(sources, link["source_id"], link["last_source"])
        daily = json.loads(row["daily"])
        inputs = json.loads(row["inputs"])
        needed = (set(inputs["flows"]) | set(inputs.get("transfers", {}))) & days
        if needed:
            _restore_balances(sources, row, daily, link["anchor"])
    receipts = None
    for day in sorted(days):
        point = daily.get(day, {})
        queued = db.execute("SELECT amount,applied FROM shadow_flows WHERE account_id=? AND day=?", (aid, day)).fetchone()
        assets = db.execute("SELECT cash,moves FROM shadow_assets WHERE account_id=? AND day=?", (aid, day)).fetchone()
        expected = bool(point.get("flow") or point.get("transfers"))
        error = f"journal_flow_mismatch: {day}"
        if link["boundary"] and day >= link["boundary"] and not queued and not assets:
            continue
        if (day in needed and not point) or expected != bool(queued) or bool(point.get("transfers")) != bool(assets):
            raise ValueError(error)
        if not queued:
            continue
        if day not in needed or decimal(queued["amount"]) != decimal(point["flow"]) or queued["applied"] not in (0, 1):
            raise ValueError(error)
        if assets and (decimal(assets["cash"]) != decimal(point["cash_flow"])
                       or assets["moves"] != encode(point["transfers"])):
            raise ValueError(error)
        if receipts is None:
            receipts = _transfer_events(db, aid, row["market"])
        if queued["applied"]:
            _opening_cash(day, row["market"], point, decimal(0), queued["amount"], assets, receipts[day])
        elif receipts[day]:
            raise ValueError(error)


def _opening_cash(day, market, real, cash, applied, assets, events):
    """Verify the transfer bundle and its posting before applying only the cash leg."""
    moves = real.get("transfers", {})
    if bool(moves) != (assets is not None) or bool(moves or real["flow"]) != (applied is not None):
        raise ValueError("ledger_evidence_break")
    expected = {}
    if applied is not None:
        trading_day = session(market, date.fromisoformat(day))
        if trading_day is None:
            raise ValueError("ledger_evidence_break")
        opening = timestamp(trading_day.opens)
        expected["external_flow"] = [(opening, encode({"amount": applied}))]
        if moves:
            expected["asset_transfer"] = [(opening, encode(moves))]
            value = sum(move["qty"] * decimal(move["mark"]) for move in moves.values())
            if (encode(evidence_json(assets["moves"])) != encode(moves)
                    or decimal(assets["cash"]) != decimal(real["cash_flow"])
                    or float(decimal(assets["cash"]) + value) != real["flow"]):
                raise ValueError("ledger_evidence_break")
    if events != expected:
        raise ValueError("ledger_evidence_break")
    if applied is not None:
        cash = money(cash + decimal(assets["cash"] if moves else applied))
    return cash


def _execution_cash(cash, fills):
    """Replay fills in ledger order, rounding cash after each execution."""
    for fill in fills:
        fee = decimal(fill["fee"])
        components = evidence_json(fill["fee_breakdown"])
        params = evidence_json(fill["fee_params"])
        if (not isinstance(components, dict) or not components or not isinstance(params, dict)
                or not isinstance(params.get("overrides"), dict)):
            raise ValueError("ledger_evidence_break")
        amounts = {key: decimal(value) for key, value in components.items()}
        price = decimal(fill["price"])
        expected = calculate(
            params, fill["market"], date.fromisoformat(fill["session_date"]), fill["side"],
            fill["qty"], price, is_etf=bool(fill["is_etf"]),
        )
        if (price <= 0 or min(amounts.values()) < 0 or expected.total != fee
                or expected.breakdown != amounts):
            raise ValueError("ledger_evidence_break")
        consideration = price * fill["qty"]
        cash = money(cash + (consideration if fill["side"] == "sell" else -consideration) - fee)
    return cash


def _inventory_close(units, market, splits, transfers, fills, marks, value, *, journal=None):
    """Roll single-market Shadow inventory forward and reconcile recorded closing lots."""
    # Shadow starts with a single lot per symbol. The simulator pays fractional
    # remainders in cash at the close, before they can enter tradable inventory.
    for symbol, ratio in splits.items():
        units[symbol] = int(units[symbol] * ratio)
    for symbol, move in transfers.items():
        units[symbol] += move["qty"]
        if units[symbol] < 0:
            raise ValueError("ledger_evidence_break")
    for fill in fills:
        units[fill["symbol"]] += fill["qty"] if fill["side"] == "buy" else -fill["qty"]
        if units[fill["symbol"]] < 0:
            raise ValueError("ledger_evidence_break")
    if marks is None:
        # Older ledgers did not save position marks. Never invent a price.
        return
    lots = evidence_json(marks)
    if not isinstance(lots, list):
        raise ValueError("ledger_evidence_break")
    held = defaultdict(int)
    prices = {}
    total = decimal(0)
    for lot in lots:
        qty, close = lot["qty"], decimal(lot["close"])
        if (type(qty) is not int or qty <= 0 or close <= 0
                or lot["market"] != market or lot["currency"] != _CURRENCIES[market]
                or decimal(lot.get("conversion", 1)) != 1 or qty * close != decimal(lot["value"])):
            raise ValueError("ledger_evidence_break")
        symbol = lot["symbol"]
        if prices.setdefault(symbol, close) != close:
            raise ValueError("ledger_evidence_break")
        if journal is not None and symbol in journal:
            # Match fetch_frames (float bars) and reconstruct (decimal times journal units).
            position = journal[symbol]
            if float(decimal(float(close)) * position["qty"]) != float(position["value"]):
                raise ValueError("ledger_evidence_break")
        held[symbol] += qty
        total += qty * close
    if held != {s: n for s, n in units.items() if n} or money(total) != value:
        raise ValueError("ledger_evidence_break")


def _forward_baskets(db, aid, anchor, end, market):
    """Recover the executed binding per day, ignoring unexecuted targets after a version switch."""
    baskets = {}
    for row in db.execute(
        # Start from receipts so a second execution with a missing target
        # still invalidates that day. Unexecuted targets remain irrelevant.
        """SELECT r.request_id,r.request_hash,r.result_ref,substr(r.request_id,-10) AS session_date,
                  t.targets,t.computed_at_utc,t.fee_params,t.version_sha256,
                  v.sha256,v.stored_at_utc,v.effective_from_utc
           FROM requests r
           LEFT JOIN strategy_targets t ON t.account_id=r.account_id
             AND t.binding_id=substr(r.request_id,1,length(r.request_id)-11)
             AND t.session_date=substr(r.request_id,-10)
           LEFT JOIN strategy_versions v ON v.account_id=t.account_id AND v.binding_id=t.binding_id
           WHERE r.account_id=? AND r.kind='basket' AND substr(r.request_id,-11,1)=':'
             AND substr(r.request_id,-10)>? AND substr(r.request_id,-10)<=?""",
        (aid, anchor, end),
    ):
        day = row["session_date"]
        if day in baskets:
            baskets[day] = None
            continue
        baskets[day] = None
        try:
            current = session(market, date.fromisoformat(day))
            checked_decision(row["targets"], "personal", isolation="builtin")
            # The journal reconciles historical transfers too. Flag delayed
            # decisions separately below. Projects excludes these from forward scores.
            if (not current
                    or row["result_ref"] != timestamp(current.opens)
                    or not row["sha256"] or row["request_hash"] != row["version_sha256"]
                    or row["sha256"] != row["version_sha256"]
                    or row["effective_from_utc"] != row["stored_at_utc"]
                    or not datetime.fromisoformat(row["stored_at_utc"]) <= datetime.fromisoformat(row["computed_at_utc"])
                    or datetime.fromisoformat(row["stored_at_utc"]) >= current.commitment):
                continue
            baskets[day] = (row, timestamp(current.commitment))
        except (TypeError, ValueError, OverflowError):
            continue
    return baskets


def _forward_fills(db, aid, anchor, end, market, baskets):
    """Match each filled strategy order to one receipt in the same account and session."""
    expected = {
        r["id"]: r["session_date"]
        for r in db.execute(
            """SELECT id,session_date FROM orders WHERE account_id=? AND status='filled'
               AND session_date>? AND session_date<=?""", (aid, anchor, end),
        )
    }
    receipts = []
    invalid = []
    for fill in db.execute(
        """SELECT f.order_id,f.session_date,o.symbol,o.side,f.qty,f.price,f.fee,f.fee_breakdown,
                  f.hindsight,o.qty AS ordered,o.source,s.market,s.currency,f.fill_instant,s.is_etf,
                  f.data_source,f.rules_version,a.rules_version AS account_rules,
                  o.client_order_id,o.request_hash,o.phase,o.type,o.submitted_at,o.next_fill_instant,
                  o.commitment_utc,o.fee_params
           FROM fills f JOIN accounts a ON a.id=f.account_id
           LEFT JOIN orders o ON f.order_id=o.id AND f.account_id=o.account_id
           LEFT JOIN symbols s ON s.symbol=o.symbol
           WHERE f.account_id=? AND f.session_date>? AND f.session_date<=? ORDER BY f.rowid""",
        (aid, anchor, end),
    ):
        day = fill["session_date"]
        basket = baskets.get(day)
        if (not basket or expected.get(fill["order_id"]) != day or fill["hindsight"]
                or fill["source"] != "strategy" or fill["side"] not in ("buy", "sell")
                or type(fill["qty"]) is not int or fill["qty"] <= 0
                or not isinstance(fill["data_source"], str) or not fill["data_source"].strip()
                or fill["is_etf"] not in (0, 1) or fill["rules_version"] != fill["account_rules"]
                or fill["ordered"] != fill["qty"] or fill["market"] != market
                or fill["currency"] != _CURRENCIES[market]):
            invalid.append(day)
            continue
        target, commitment = basket
        if (fill["phase"] != "open" or fill["type"] != "market"
                or fill["client_order_id"] != target["request_id"] + ":" + fill["symbol"]
                or fill["request_hash"] != encode([fill["symbol"], fill["side"], fill["qty"]])
                or fill["fee_params"] != target["fee_params"]
                or fill["submitted_at"] != target["computed_at_utc"]
                or fill["commitment_utc"] != commitment
                or fill["next_fill_instant"] != target["result_ref"]
                or fill["fill_instant"] != target["result_ref"]):
            invalid.append(day)
            continue
        del expected[fill["order_id"]]
        receipts.append(fill)
    return receipts, min((*invalid, *expected.values()), default=None)


def _restore_balances(sources, row, daily, anchor):
    """Recover exact marks before a withdrawal can turn float residue into a loss."""
    from src.portfolio.attribution import _check, _verify_marks

    try:
        payload = study_with_history(sources, row["version"])["payload"]
        _verify_marks(payload, daily, sorted(daily), row["market"])
        inputs = json.loads(row["inputs"])
        for day, point in daily.items():
            if day < anchor:
                continue
            invested = sum((p["value"] for p in point["positions"].values()), decimal(0))
            nav = decimal(point["cash"]) + invested
            _check(decimal(point["value"]), invested, day)
            _check(decimal(point["nav"]), nav, day)
            flow = journal_flow(day, inputs, point)
            if point.get("transfers"):
                point.setdefault("cash_flow", str(inputs["flows"].get(day, 0)))
            point.update(value=invested, nav=nav, exact_flow=flow)
    except (KeyError, TypeError, IndexError, AttributeError, zlib.error) as exc:
        raise ValueError("journal_evidence_unavailable") from exc


def compare(ledger, aid, *, sources=None, marks=None, gap_history=None, split_marks=None, journal_credits=None):
    """Compute linked daily returns only on common forward observations.

    Args:
        ledger: Paper store.
        aid: Simulated account ID.
        sources: Shared source snapshot for a multi-account comparison.
        marks: Optional sink for verified real, simulated and flow valuations.
        gap_history: Optional cumulative local terms for common-date aggregation.
        split_marks: Optional mapping of verified overnight Shadow split ratios by day.
        journal_credits: Optional verified net credits on unfunded journal dates.

    Returns:
        Common daily curves, return difference and diagnostics without trade details.
    """
    db = ledger.connection
    link = db.execute("SELECT * FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
    if not link:
        return None
    events = [
        (r[0], evidence_json(r[1]))
        for r in db.execute(
            """SELECT code,detail FROM events WHERE account_id=? AND kind='shadow'
               AND code IN ('tracking_started','version_changed') ORDER BY id""",
            (aid,),
        )
    ]
    starts = [detail for code, detail in events if code == "tracking_started"]
    with store(readonly=True) if sources is None else nullcontext(sources) as sources:
        row = get_study(sources, link["source_id"], link["last_source"] if link["ended"] else None)
        daily = json.loads(row["daily"])
        actions = json.loads(row["inputs"]).get("actions", {})
        basis = _opening_basis(db, link, starts, sources, row, daily)
        _restore_balances(sources, row, daily, link["anchor"])
    paper = {r["date"]: r for r in db.execute("SELECT * FROM nav WHERE account_id=? ORDER BY date", (aid,))}
    for day in pending_dates(db, aid):
        paper.pop(day, None)
    holdings = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_holdings'").fetchone():
        holdings = dict(db.execute("SELECT date,marks FROM nav_holdings WHERE account_id=?", (aid,)))
    flows = {
        r["day"]: r["amount"]
        for r in db.execute("SELECT * FROM shadow_flows WHERE account_id=? AND applied=1", (aid,))
    }
    curve = []
    returns = _PairedReturns()
    journal_entries = defaultdict(list)
    for record in json.loads(row["records"]):
        journal_entries[record["when"][:10]].append(record)
    before_real = before_paper = daily[link["anchor"]]["nav"]
    account = ledger.account(aid)
    currency = account["base_currency"]
    compatible = currency == _CURRENCIES[row["market"]]
    end = link["ended"] or row["through"]
    baskets = _forward_baskets(db, aid, link["anchor"], end, row["market"])
    receipts, bad_fill = _forward_fills(db, aid, link["anchor"], end, row["market"], baskets)
    assets = {r["day"]: r for r in db.execute("SELECT * FROM shadow_assets WHERE account_id=?", (aid,))}
    trades = defaultdict(list)
    for fill in receipts:
        trades[fill["session_date"]].append(fill)
    credits = defaultdict(lambda: defaultdict(int))
    splits = defaultdict(dict)
    paid = Counter()
    receivable = decimal(0)
    invalid = set()
    try:
        postings = _transfer_events(db, aid, row["market"])
        _corporate_cash(db, aid, row["market"], link["anchor"], end, credits=credits, invalid=invalid, splits=splits, paid=paid)
        initial = json.loads(account["initial_state"])
        anchor = daily[link["anchor"]]
        cash = money(decimal(anchor["cash"]))
        units = defaultdict(int)
        for position in initial["positions"]:
            units[position["symbol"]] += position["qty"]
        if (decimal(initial["cash"][currency]) != decimal(anchor["cash"])
                or units != {symbol: p["qty"] for symbol, p in anchor["positions"].items()}):
            compatible = False
    except (ValueError, TypeError, KeyError, ArithmeticError, OverflowError):
        # An undated posting cannot be assigned to a verified interval.
        compatible = False
    if compatible:
        activity = flows.keys() | assets.keys() | postings.keys() | trades.keys() | credits.keys()
        invalid.update(day for day in activity - daily.keys() if link["anchor"] < day <= end)
        if bad_fill:
            invalid.add(bad_fill)
        broken = min(invalid, default=None)
    if compatible and marks is not None:
        opening = decimal(before_real)
        marks[link["anchor"]] = (opening, opening, decimal(0))
    cutoff = link["boundary"]
    evidence_break = None
    reason = None if compatible else "ledger_evidence_break"
    for day, real in sorted(daily.items()):
        if not compatible:
            break
        if day <= link["anchor"]:
            continue
        if link["ended"] and day > link["ended"]:
            break
        point = paper.get(day)
        flow = real["flow"]
        try:
            applied_flow = float(decimal(flows.get(day, 0)))
        except (ValueError, ArithmeticError):
            reason = "ledger_evidence_break"
            evidence_break = {"date": day, "check": "transfer"}
            break
        if (cutoff and day >= cutoff) or flow != applied_flow or (real.get("transfers") and day not in flows):
            reason = "cashflow_break"
            evidence_break = {"date": day, "check": "transfer"}
            break
        if broken and day >= broken:
            reason = "ledger_evidence_break"
            check = "execution" if broken == bad_fill else "close"
            if broken in paper and broken in daily and not baskets.get(broken):
                check = "decision"
            evidence_break = {"date": broken, "check": check}
            break
        if not point or point["provisional"] or point["hindsight"]:
            reason = "waiting_for_common_marks"
            break
        check = "close"
        try:
            current = session(row["market"], date.fromisoformat(day))
            if (point["isolation_level"] != "builtin" or current is None
                    or current.closes > datetime.fromisoformat(account["cursor_utc"])):
                raise ValueError("ledger_evidence_break")
            # Only overnight units participate, including shares sold at this open.
            # A frozen source retains terms even when its real position was flat.
            overnight = {}
            for symbol, quantity in units.items():
                if quantity:
                    ratio = splits.get(day, {}).get(symbol, 1)
                    if ratio != decimal(actions.get(day, {}).get(symbol, {}).get("ratio", 1)):
                        raise ValueError("ledger_evidence_break")
                    overnight[symbol] = ratio
            posted = credits.get(day, {})
            receivable += posted.get("dividend_effect", 0) - paid[day]
            check = "transfer"
            cash = _opening_cash(
                day, row["market"], real, cash + paid[day],
                flows.get(day), assets.get(day), postings.get(day, {}),
            )
            check = "decision"
            if not baskets.get(day):
                raise ValueError("ledger_evidence_break")
            check = "execution"
            cash = _execution_cash(cash, trades.get(day, ()))
            check = "close"
            cash += posted.get("fractional_cash", 0)
            _inventory_close(
                units, row["market"], splits.get(day, {}), real.get("transfers", {}),
                trades.get(day, ()), holdings.get(day), decimal(point["market_value_base"]),
                journal=real["positions"],
            )
            nav, closing_cash, invested = closing_balance(
                dict(point, closing_marks=holdings.get(day)), base=currency, exact_marks=True,
            )
            if cash != closing_cash or nav - closing_cash - invested != receivable:
                raise ValueError("ledger_evidence_break")
            # Carry the same verified lot precision into returns and every gap term.
            paper[day] = dict(point, nav_base=nav, market_value_base=invested)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            reason = "ledger_evidence_break"
            evidence_break = {"date": day, "check": check}
            break
        flow = real["exact_flow"]
        capital = before_real + flow
        credit = decimal(0)
        if not capital:
            credit = dividend_only_credit(journal_entries[day], currency, real)
            if credit is None:
                reason = "nonpositive_base"
                break
        point_returns = returns.append(day, (capital, before_paper + flow), (real["nav"], nav),
                                       journal_credit=credit)
        if point_returns is None:
            reason = "nonpositive_base"
            break
        if journal_credits is not None and credit:
            journal_credits[day] = credit
        before_real, before_paper = real["nav"], nav
        if split_marks is not None and overnight:
            split_marks[day] = overnight
        if marks is not None:
            marks[day] = (decimal(before_real), nav, decimal(flow))
        curve.append({"date": day, **point_returns})
    through = curve[-1]["date"] if curve else None
    result = {
        "opening_basis": basis if compatible else "unknown",
        "activity_source": "journal",
        "segments": [detail for _, detail in events],
        **({"evidence_break": evidence_break} if evidence_break else {}),
        "anchor": link["anchor"],
        "version": link["version"],
        "source_id": link["source_id"],
        "journal_version": row["version"],
        "real_through": row["through"],
        "paper_through": max(paper, default=None),
        "through": through,
        "reason": reason,
        "curve": curve,
        "stopped": link["ended"] is not None,
        "difference_pp": None,
    }
    if through:
        records = [r for day in sorted(journal_entries) if link["anchor"] < day <= through for r in journal_entries[day]]
        for record in records:
            verify_settlement(record, _CURRENCIES[row["market"]])
        paper_fills = [r for r in receipts if r["session_date"] <= through]
        credits = {day: amounts for day, amounts in credits.items() if day <= through}
        activity = {}
        history = _gap_history(link["anchor"], curve, daily, paper, records, paper_fills, credits, activity=activity)
        deviations, executions, breakdown = _session_gaps(
            link["anchor"], curve, history, daily, paper, activity, credits, paid
        )
        result.update(deviations=deviations, executions=executions)
        if gap_history is not None:
            gap_history.update(history)
        totals = history[through]
        gap = decimal(paper[through]["nav_base"]) - decimal(before_real)
        result["attribution"] = {
            **breakdown,
            **_coverage_summary(totals),
            "currency": currency,
            "gap": float(gap),
            **{key: float(totals[key]) for key in ("fees_saved", "unmatched_cash", "dividend_effect", "fractional_cash")},
            "matched_sides": totals["matched_sides"],
            "price_effect": float(totals["price_effect"]) if totals["matched_sides"] else None,
            "closing_positions": float(totals["position_change"]),
            "unexplained": float(gap - sum(totals[key] for key in _GAP_TERMS)),
        }
        result["activity"] = {
            "real": sum(r["side"] != "dividend" for r in records),
            "paper": len(paper_fills),
        }
        result["exposure"] = {
            "real": float(daily[through]["value"] / before_real) if before_real else None,
            "paper": float(decimal(paper[through]["market_value_base"]) / before_paper) if before_paper else None,
        }
        returns.finish(result)
        late = [day for day, basket in baskets.items() if day <= through and basket
                and datetime.fromisoformat(basket[0]["computed_at_utc"]) >= datetime.fromisoformat(basket[1])]
        if late:
            result["first_late_decision"] = min(late)
    from .divergence import first

    orders = defaultdict(list)
    for order in db.execute("SELECT session_date,symbol,side,status,reason_code FROM orders WHERE account_id=?", (aid,)):
        orders[order["session_date"]].append(order)
    result["first_divergence"] = first(result, orders, journal_entries, trades, baskets)
    return result


class _PairedReturns:
    def __init__(self):
        from src.portfolio.journal_returns import JournalReturns

        self.chains = {"real": JournalReturns(), "paper": JournalReturns()}

    def append(self, day, capitals, closes, *, journal_credit=0):
        # Never transfer a journal entitlement to the independent simulation.
        sides = list(zip(self.chains.items(), capitals, closes, (journal_credit, 0), strict=True))
        if any(base < 0 or nav < 0 or (not base and nav != credit)
               for _, base, nav, credit in sides):
            return None
        return {key: chain.append(day, base, nav, dividend_credit=credit)
                for (key, chain), base, nav, credit in sides}

    def finish(self, result):
        curve = result["curve"]
        last = curve[-1]
        if last["real"] is None or last["paper"] is None:
            for key, chain in self.chains.items():
                result[key + "_periods"] = chain.summary(include_periods=True)["return_periods"]
            return
        result["difference_pp"] = 100 * (last["paper"] - last["real"])
        result["risk"] = {key: _risk(curve, key) for key in self.chains}


def _risk(curve, key):
    import numpy as np

    wealth = np.array([1.0] + [1 + r[key] for r in curve])
    returns = np.diff(wealth) / wealth[:-1]
    return {
        "max_drawdown": float((wealth / np.maximum.accumulate(wealth) - 1).min()),
        "daily_volatility": float(returns.std(ddof=1)) if len(returns) > 1 else None,
    }


def change(ledger, aid, now, version):
    """Stop at the last booked mark or adopt a same-source future candidate.

    Args:
        ledger: Simulation database.
        aid: Shadow identifier.
        now: Server clock.
        version: Accepted source version or None to stop.

    Raises:
        ValueError: Missing marks, conflicting positions or missed deadline.
    """
    from .store import restore_history

    with ledger.transaction() as db:
        account = ledger.account(aid)
        link = db.execute("SELECT * FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
        if not link:
            raise ValueError("shadow_account_required")
        last = (
            db.execute("SELECT max(date) FROM nav WHERE account_id=?", (aid,)).fetchone()[0] or link["anchor"]
        )
        if version is None:
            if not link["ended"]:
                db.execute("UPDATE shadow_links SET ended=? WHERE account_id=?", (last, aid))
                ledger.event(aid, now, "shadow", "tracking_stopped", {"through": last})
                ledger.bump(aid)
            return
        if link["ended"] or link["boundary"]:
            raise ValueError("restart_from_reconciled_snapshot")
        if link["version"] == version:
            return
        with store(readonly=True) as sources:
            row = get_study(sources, link["source_id"], version)
        market = row["market"]
        first = next_session(market, date.fromisoformat(last) + timedelta(days=1))
        if first.commitment <= now or first.day <= last_completed_day(market, now) or row["through"] > last:
            raise ValueError("settle_before_next_commitment")
        model = json.loads(row["report"])["model"]
        if not model:
            raise ValueError("unverified_strategy")
        frames, metadata = restore_history(row)
        strategy = strategy_for(
            model,
            frames[model["benchmark"]].index[0].date().isoformat(),
            row["through"],
            json.loads(row["daily"])[row["through"]]["nav"],
        )
        if load_run(row["run_id"]).digest != strategy.digest:
            raise ValueError("personal_version_modified")
        state = db.execute(
            "SELECT state FROM personal_state WHERE account_id=? AND binding_id=?",
            (aid, account["binding_id"]),
        ).fetchone()
        if not state or set(json.loads(state[0])["active"]) - set(model["universe"]):
            raise ValueError("missing_inherited_position_history")
        Binding(
            strategy,
            row["run_id"],
            tuple(metadata[c] for c in strategy.config["codes"]),
            "builtin",
            first.day,
            {},
        ).apply(ledger, aid, now)
        db.execute(
            "INSERT INTO personal_state VALUES (?,?,?)", (aid, ledger.account(aid)["binding_id"], state[0])
        )
        db.execute("UPDATE shadow_links SET version=? WHERE account_id=?", (version, aid))
        ledger.event(
            aid, now, "shadow", "version_changed", {"version": version, "effective": first.day.isoformat()}
        )


def _check_portfolio(snapshot, source, market, anchor, marks, now):
    if not snapshot:
        raise ValueError("portfolio_snapshot_unavailable")
    captured = datetime.fromisoformat(snapshot["created_at"])
    if captured < session(market, anchor).closes or captured > now:
        raise ValueError("refresh_portfolio_after_close")

    def selected(row):
        return (row.get("source_id") or row.get("broker")) == source

    accounts = [a for a in snapshot["accounts"] if selected(a)]
    if len(accounts) != 1 or accounts[0]["status"] != "ok":
        raise ValueError("refresh_selected_portfolio_source")
    account = accounts[0]
    lots = list(filter(selected, snapshot["positions"]))
    positions = opening_positions(account, lots, snapshot.get("fx"))
    ccy = _CURRENCIES[market]
    if len(positions) != account.get("position_count") or positions != {s: p["qty"] for s, p in marks["positions"].items()}:
        raise ValueError("portfolio_position_mismatch")
    cash = account["balance_details"][0]["cash_infos"][0]
    if cash["currency"] != ccy:
        raise ValueError("portfolio_cash_not_verifiable")
    if money(decimal(cash["available_cash"])) != money(decimal(marks["cash"])):
        raise ValueError("portfolio_cash_mismatch")
    return _account_pin(account)
