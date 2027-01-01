"""Qualify frozen daily Paper decisions in the same read transaction as NAV."""

from datetime import date
import json
import math

from src.paper.calendar import session
from src.paper.prices import normalize
from src.projects.thesis_review import instant


def trace(db, account, binding, through):
    """Explain orders and reject backfilled targets, versions and trades.

    Args:
        db: Read-only Paper connection inside a snapshot.
        account: Visible strategy simulation.
        binding: Verified attachment.
        through: Last confirmed close.

    Returns:
        Dated decision trail, first gap, fees and observed benchmark.
    """
    if not through:
        return dict(reason="missing_closes", days=[])
    market = normalize(next(iter(binding.strategy.symbols.values())).removeprefix("local:"))[1]
    aid, bid = account["id"], account["binding_id"]
    cursor = db.cursor()
    import sqlite3

    cursor.row_factory = sqlite3.Row
    days, issues, fees, benchmarks = [], [], 0.0, []
    flows = {r[0] for r in db.execute("SELECT day FROM shadow_flows WHERE account_id=? AND applied=1", (aid,))}
    constraints = {}
    for code, detail in db.execute(
        "SELECT code,detail FROM events WHERE account_id=? AND kind='strategy' AND code IN ('below_minimum','personal_plan','capacity')",
        (aid,),
    ):
        event = json.loads(detail)
        constraints.setdefault(event["day"], []).append(dict(event, code=code))
    attached = instant(binding.stored_at)
    for row in cursor.execute(
        """SELECT t.*,n.benchmark_close,n.nav_base FROM strategy_targets t
        LEFT JOIN nav n ON n.account_id=t.account_id AND n.date=t.session_date
        WHERE t.account_id=? AND t.binding_id=? AND t.session_date<=? ORDER BY t.session_date""",
        (aid, bid, through),
    ):
        day = row["session_date"]
        current = session(market, date.fromisoformat(day))
        decision = instant(row["computed_at_utc"])
        if row["version_sha256"] != binding.strategy.digest:
            issues.append("version_changed")
        if not current or not current.scheduled or not attached <= decision < current.commitment:
            issues.append("late_decision")
        target = json.loads(row["targets"])
        info = dict(
            day=day,
            decided=row["computed_at_utc"],
            commitment=current and current.commitment.isoformat(),
            targets=target,
            orders=[],
            constraints=constraints.get(day, []),
            external_flow=day in flows,
            fee_schedule=row["fee_params"],
            nav=row["nav_base"],
        )
        info["market"] = market
        days.append(info)
        benchmarks.append(row["benchmark_close"])
        orders = db.cursor()
        orders.row_factory = sqlite3.Row
        for order in orders.execute(
            """SELECT o.id,o.symbol,o.side,o.qty,o.submitted_at,o.client_order_id,
            o.source,o.status,o.reason_code,o.commitment_utc,o.phase,o.type,o.next_fill_instant,f.fill_instant,f.price,f.qty as filled,f.fee,f.hindsight
            FROM orders o LEFT JOIN fills f ON o.id=f.order_id AND f.account_id=o.account_id
            WHERE o.account_id=? AND (o.session_date=? OR f.session_date=?)""",
            (aid, day, day),
        ):
            if (
                not current
                or order["source"] != "strategy"
                or order["client_order_id"] != bid + ":" + day + ":" + order["symbol"]
                or order["phase"] != "open"
                or order["type"] != "market"
                or instant(order["next_fill_instant"]) != current.opens
                or (order["status"] == "filled") != bool(order["fill_instant"])
                or instant(order["submitted_at"]) != decision
                or instant(order["commitment_utc"]) != current.commitment
            ):
                issues.append("unlinked_order")
            if order["fill_instant"]:
                if (
                    not current
                    or order["hindsight"]
                    or not decision < current.commitment <= current.opens == instant(order["fill_instant"])
                ):
                    issues.append("late_fill")
                if day != days[0]["day"]:
                    fees += float(order["fee"])
            info["orders"].append({k: order[k] for k in order.keys() if k not in ("client_order_id", "id")})
        _explain(info)
    benchmark = None
    if len(benchmarks) > 1 and all(x is not None and math.isfinite(float(x)) and float(x) > 0 for x in benchmarks):
        benchmark = float(benchmarks[-1]) / float(benchmarks[0]) - 1
    if not math.isfinite(fees):
        raise ValueError("invalid cost")
    return dict(
        reason=issues[0] if issues else None,
        days=days,
        fees=fees,
        benchmark=benchmark,
        benchmark_name=account["benchmark"],
        currency=account["base_currency"],
        attached=binding.stored_at,
    )


def _explain(info):
    """Summarize recorded entry rules, limits and fills for one Paper session."""
    target = info["targets"]
    limits = {}
    if "observation" in target:
        observed = target["observation"]
        hits = set(observed["ranked"])
        info["conditions"] = {c: c in hits for c in observed["pool"]}
        info["input_through"] = observed.get("input_through")
        for event in info["constraints"]:
            if event["code"] != "personal_plan":
                continue
            info["weights"] = event["weights"]
            eligible = set(event["eligible"])
            ranked = [c for c in observed["ranked"] if c in eligible]
            slots = min(int(event["tokens"]), event["cap"])
            for c in ranked[slots:]:
                if event["weights"].get(c) == 0:
                    limits[c] = "entry_limit"
    elif "weights" in target:
        info["weights"] = target["weights"]
    for event in info["constraints"]:
        if event["code"] == "below_minimum":
            limits[event["symbol"]] = "below_minimum"
        if event["code"] == "capacity" and event["allowed"] < event["requested"]:
            limits[event["symbol"]] = "volume_limit"
    info["limits"] = limits
    if info["orders"]:
        info["action"] = (
            "filled"
            if all(o["filled"] == o["qty"] for o in info["orders"])
            else "partial"
            if any(o["filled"] for o in info["orders"])
            else "unfilled"
        )
    elif limits:
        info["action"] = "limited"
    elif info.get("conditions") and not any(info["conditions"].values()):
        info["action"] = "no_match"
    elif "weights" in target and not any(target["weights"].values()):
        info["action"] = "zero_target"
    else:
        info["action"] = "no_order"
