"""Forward-only linkage of real observations to one independently executed paper account."""

from dataclasses import dataclass
from contextlib import nullcontext
from datetime import date, datetime, timedelta
import json

from src.config.paths import get_runtime_root
from src.paper.binding import Binding
from src.paper.calendar import local_day, next_session, session
from src.paper.fees import decimal
from src.paper.ledger import encode, timestamp
from src.paper.prices import last_completed_day, lookup
from src.paper.strategy import load_run

from .store import get_study, store
from .validation import strategy_for


@dataclass
class _Mirror:
    row: object
    binding: Binding
    marks: dict
    inherited: dict
    current: object

    @property
    def identity(self):
        return [self.row["source_id"], self.row["version"], self.binding.identity]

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
            {"anchor": self.current["through"], "version": self.row["version"], "positions": len(positions)},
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
    anchor_version=None,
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
        portfolio: Optional persisted snapshot and selected source for reconciliation.
        deadline: Optional market budget.

    Returns:
        New or previously created account ID.

    Raises:
        ValueError: Missing evidence, unavailable balance or modified rules.
    """
    previous = ledger.connection.execute(
        """SELECT a.id,a.label,l.source_id,l.version FROM requests r
        JOIN accounts a ON a.id=r.account_id LEFT JOIN shadow_links l ON a.id=l.account_id
        WHERE r.kind='create' AND r.request_id=?""",
        (request_id,),
    ).fetchone()
    if previous:
        if (previous["label"], previous["source_id"], previous["version"]) != (label, source_id, version):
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
    if portfolio:
        _check_portfolio(*portfolio, market, anchor, marks, now)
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
    ccy = instruments[0].currency
    binding = Binding(strategy, row["run_id"], instruments, "builtin", first.day, {})
    opening = _Mirror(row, binding, marks, inherited, current)
    return ledger.create(label, ccy, marks["cash"], now, request_id=request_id, opening=opening)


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
    with ledger.transaction() as db:
        account = ledger.account(aid)
        cursor = datetime.fromisoformat(account["cursor_utc"])
        for day, obs in json.loads(row["daily"]).items():
            if day <= link["anchor"] or not (obs["flow"] or obs.get("transfers")):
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


def compare(ledger, aid, *, sources=None, marks=None):
    """Compute linked daily returns only on common forward observations.

    Args:
        ledger: Paper store.
        aid: Simulated account ID.
        sources: Shared source snapshot for a multi-account comparison.
        marks: Optional sink for verified real, simulated and flow valuations.

    Returns:
        Common daily curves, return difference and diagnostics without trade details.
    """
    db = ledger.connection
    link = db.execute("SELECT * FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
    if not link:
        return None
    with store(readonly=True) if sources is None else nullcontext(sources) as sources:
        row = get_study(sources, link["source_id"], link["last_source"] if link["ended"] else None)
    daily = json.loads(row["daily"])
    paper = {r["date"]: r for r in db.execute("SELECT * FROM nav WHERE account_id=? ORDER BY date", (aid,))}
    flows = {
        r["day"]: float(r["amount"])
        for r in db.execute("SELECT * FROM shadow_flows WHERE account_id=? AND applied=1", (aid,))
    }
    curve = []
    real_total = simulated_total = 1.0
    before_real = before_paper = daily[link["anchor"]]["nav"]
    if marks is not None:
        opening = decimal(before_real)
        marks[link["anchor"]] = (opening, opening, decimal(0))
    cutoff = link["boundary"]
    reason = None
    for day, real in daily.items():
        if day <= link["anchor"]:
            continue
        if link["ended"] and day > link["ended"]:
            break
        point = paper.get(day)
        flow = real["flow"]
        if (
            cutoff
            and day >= cutoff
            or flow != flows.get(day, 0)
            or real.get("transfers")
            and day not in flows
        ):
            reason = "cashflow_break"
            break
        if not point or point["provisional"] or point["hindsight"]:
            reason = "waiting_for_common_marks"
            break
        if min(before_real, before_paper) + flow <= 0:
            reason = "nonpositive_base"
            break
        real_total *= real["nav"] / (before_real + flow)
        simulated_total *= float(point["nav_base"]) / (before_paper + flow)
        before_real, before_paper = real["nav"], float(point["nav_base"])
        if marks is not None:
            marks[day] = (decimal(before_real), decimal(point["nav_base"]), decimal(flow))
        curve.append({"date": day, "real": real_total - 1, "paper": simulated_total - 1})
    through = curve[-1]["date"] if curve else None
    segments = [
        json.loads(r[0])
        for r in db.execute(
            "SELECT detail FROM events WHERE account_id=? AND code IN ('tracking_started','version_changed') ORDER BY id",
            (aid,),
        )
    ]
    result = {
        "segments": segments,
        "anchor": link["anchor"],
        "version": link["version"],
        "source_id": link["source_id"],
        "real_through": row["through"],
        "paper_through": max(paper, default=None),
        "through": through,
        "reason": reason,
        "curve": curve,
        "stopped": link["ended"] is not None,
        "difference_pp": 100 * (simulated_total - real_total) if curve else None,
    }
    if through:
        real_entries = {
            (d, s) for d, r in daily.items() if link["anchor"] < d <= through for s in r["entries"]
        }
        paper_entries = {
            (r[0], r[1])
            for r in db.execute(
                """SELECT f.session_date,o.symbol FROM fills f
                         JOIN orders o ON f.order_id=o.id WHERE f.account_id=? AND o.side='buy'
                         AND f.session_date<=?""",
                (aid, through),
            )
        }
        result["deviations"] = {
            "real_only": len(real_entries - paper_entries),
            "paper_only": len(paper_entries - real_entries),
            "same_day": len(real_entries & paper_entries),
        }
        records = [r for r in json.loads(row["records"]) if link["anchor"] < r["when"][:10] <= through]
        paper_fills = db.execute(
            "SELECT fee FROM fills WHERE account_id=? AND session_date<=?", (aid, through)
        ).fetchall()
        fees = sum(float(r["fee"]) for r in records) - sum(float(r[0]) for r in paper_fills)
        gap = before_paper - before_real
        result["attribution"] = {
            "currency": ledger.account(aid)["base_currency"],
            "gap": gap,
            "fees_saved": fees,
            "unexplained": gap - fees,
        }
        result["activity"] = {
            "real": sum(r["side"] != "dividend" for r in records),
            "paper": len(paper_fills),
        }
        result["exposure"] = {
            "real": daily[through]["value"] / before_real if before_real else None,
            "paper": float(paper[through]["market_value_base"]) / before_paper if before_paper else None,
        }
        result["risk"] = {key: _risk(curve, key) for key in ("real", "paper")}
    return result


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
    if account.get("unpriced_position_count") or account.get("unpriced_or_other_usd"):
        raise ValueError("unresolved_portfolio_assets")
    from src.paper.prices import normalize
    from src.paper.fees import money

    ccy = {"cn_a": "CNY", "hk": "HKD", "us": "USD"}[market]
    positions = {}
    for p in filter(selected, snapshot["positions"]):
        if p["currency"] != ccy or p["asset_type"] not in ("stock", "etf") or not p.get("priced"):
            raise ValueError("unresolved_portfolio_assets")
        code, venue = normalize(p["symbol"])
        if venue != market or code in positions:
            raise ValueError("portfolio_instrument_mismatch")
        positions[code] = decimal(p["quantity"])
    if positions != {s: p["qty"] for s, p in marks["positions"].items()}:
        raise ValueError("portfolio_position_mismatch")
    infos = [info for detail in account.get("balance_details", []) for info in detail.get("cash_infos", [])]
    if len(infos) != 1 or infos[0]["currency"] != ccy or infos[0].get("available_cash") is None:
        raise ValueError("portfolio_cash_not_verifiable")
    if any(infos[0].get(k) != 0 for k in ("frozen_cash", "settling_cash")):
        raise ValueError("portfolio_unsettled_balance")
    if money(decimal(infos[0]["available_cash"])) != money(decimal(marks["cash"])):
        raise ValueError("portfolio_cash_mismatch")
