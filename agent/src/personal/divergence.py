"""Explain observable journal differences and branch one frozen personal rule."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
import json
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.config.paths import get_runtime_root
from src.paper.calendar import MARKETS, PROBES, READY_DELAY, session
from src.paper.fees import decimal
from src.paper.ledger import Ledger, encode
from src.paper.prices import Bar
from src.paper.settle import _process
from .store import get_study, restore_history, store


class Branch(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    account_id: str = Field(min_length=1)
    journal_version: str
    version: str
    through: date
    parameter: Literal["weight", "hold", "stop"]
    value: float = Field(gt=0, strict=True)


def _units(rows):
    quantities = Counter()
    for row in rows:
        if row["side"] != "dividend":
            quantities[row["symbol"], row["side"]] += row["qty"]
    return quantities


def first(result, orders, records, trades, baskets):
    """Summarize the first verified discrepancy without exposing individual trades."""
    if result["opening_basis"] == "unknown":
        return dict(stage="unknown", reason="opening_basis")
    for point in result["curve"]:
        day = point["date"]
        observed = _units(records.get(day, []))
        filled = _units(trades.get(day, []))
        causes = set()
        gap = point["session_gap"]
        if gap["dividend_effect"] or gap["fractional_cash"]:
            causes.add("funding")
        for symbol, side in observed.keys() | filled.keys():
            key = symbol, side
            if observed[key] == filled[key]:
                continue
            if side == "sell":
                causes.add("exit")
            elif not min(observed[key], filled[key]):
                causes.add("selection")
            else:
                causes.add("sizing")
        if gap["price_effect"] or (not causes and gap["fees_saved"]):
            causes.add("execution")
        if abs(gap["unexplained"]) > 0.005:
            causes.add("unknown")
        if causes:
            blocked = sorted(
                {
                    r["reason_code"] or "unknown"
                    for r in orders.get(day, [])
                    if r["status"] != "filled" and observed[r["symbol"], r["side"]]
                }
            )
            if blocked:
                causes.add("execution")
            evidence = baskets[day][0]
            return dict(
                date=day,
                stage=next(iter(causes)) if len(causes) == 1 else "unknown",
                candidates=sorted(causes),
                constraints=blocked,
                decision=evidence["request_id"],
                version_sha256=evidence["version_sha256"],
                journal_version=result["journal_version"],
                journal_count=sum(r["side"] != "dividend" for r in records.get(day, [])),
                fill_count=len(trades.get(day, [])),
                intent="unknown",
            )
    broken = result.get("evidence_break") or {}
    return dict(
        stage="funding" if result["reason"] == "cashflow_break" else (
            "unknown" if result["reason"] or not result["curve"] else "aligned"),
        reason=result["reason"],
        check=broken.get("check"),
        date=broken.get("date"),
    )


def _trace(db, aid, day):
    orders = [
        dict(r)
        for r in db.execute(
            """SELECT o.symbol,o.side,o.qty,o.status,o.reason_code,f.qty filled,f.price,f.fee
        FROM orders o LEFT JOIN fills f ON f.order_id=o.id AND f.account_id=o.account_id
        WHERE o.account_id=? AND o.session_date=? ORDER BY o.symbol,o.side""",
            (aid, day),
        )
    ]
    nav = db.execute(
        """SELECT n.cash_base,h.marks FROM nav n JOIN nav_holdings h
        USING(account_id,date) WHERE n.account_id=? AND n.date=? AND n.provisional=0""",
        (aid, day),
    ).fetchone()
    if not nav:
        raise ValueError("missing_close")
    return dict(orders=orders, cash=nav[0], positions={r["symbol"]: r["qty"] for r in json.loads(nav[1])})


def _plans(db, aid):
    plans = {}
    for r in db.execute("SELECT detail FROM events WHERE account_id=? AND code='personal_plan'", (aid,)):
        plan = json.loads(r[0])
        if plan["day"] in plans:
            raise ValueError("duplicate_plan")
        plans[plan["day"]] = plan["weights"]
    return plans


def replay(request):
    """Run a verified control and one intervention on disposable Paper ledgers.

    Args:
        request: Exact account, comparison cutoff and one changed parameter.

    Returns:
        Daily paired evidence, or the first reason the control cannot be verified.
    """
    from .comparison import compare, _forward_baskets, _inventory, _Mirror, Binding, strategy_for

    path = get_runtime_root() / "paper" / "paper.db"
    if not path.is_file():
        raise ValueError("missing_shadow_account")
    aid = request.account_id
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db, store(readonly=True) as sources:
        db.execute("BEGIN")
        original = Ledger(db, readonly=True)
        result = compare(original, aid, sources=sources)
        if (
            not result
            or result["journal_version"] != request.journal_version
            or result["version"] != request.version
        ):
            raise ValueError("refresh_shadow_comparison")
        if not result["through"] and not result.get("reason") and not result.get("stopped"):
            return dict(status="unknown", reason="awaiting_first_shared_close", rows=[],
                        anchor=result["anchor"], real_through=result["real_through"],
                        paper_through=result["paper_through"])
        if result["through"] != request.through.isoformat():
            raise ValueError("refresh_shadow_comparison")
        first_gap = result["first_divergence"]
        start = first_gap.get("date")
        if not first_gap.get("decision") or len(result["segments"]) != 1:
            return dict(status="unknown", reason="need_single_version_and_observed_gap", rows=[])
        account = original.account(aid)
        link = db.execute("SELECT * FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
        row = get_study(sources, result["source_id"], request.journal_version)
        trained = get_study(sources, result["source_id"], request.version)
        opened = get_study(sources, result["source_id"], result["segments"][0]["opening_journal_version"])
        market = row["market"]
        history = json.loads(opened["daily"])
        initial = history[result["anchor"]]
        model = json.loads(trained["report"])["model"]
        before = model[request.parameter]
        if (
            request.value == before
            or (request.parameter == "hold" and (not request.value.is_integer() or request.value > 10000))
            or (request.parameter != "hold" and request.value > 1)
        ):
            raise ValueError("choose one different weight or stop in (0,1], or an integer holding period")
        frames, metadata = restore_history(row)
        prior, _ = restore_history(trained)
        strategy = strategy_for(
            model,
            prior[model["benchmark"]].index[0].date().isoformat(),
            trained["through"],
            json.loads(trained["daily"])[trained["through"]]["nav"],
        )
        dates = [p["date"] for p in result["curve"]]
        baskets = _forward_baskets(db, aid, result["anchor"], result["through"], market)
        if any(baskets[d][0]["version_sha256"] != strategy.digest for d in dates):
            raise ValueError("strategy_digest_mismatch")
        inherited = _inventory(model, history, initial, json.loads(opened["inputs"]).get("actions"))
        days = [date.fromisoformat(d) for d in dates]
        binding = Binding(
            strategy, trained["run_id"], tuple(metadata[c] for c in strategy.config["codes"]), "builtin", days[0], {}
        )
        opening = _Mirror(trained, binding, initial, inherited, opened)
        data = {
            s: {
                dt.date(): Bar(dt.date(), *map(decimal, values), request.journal_version)
                for dt, *values in df[["open", "high", "low", "close", "volume"]].itertuples(name=None)
            }
            for s, df in frames.items()
        }
        actions = json.loads(row["inputs"]).get("actions", {})
        if (
            any(actions.get(d) for d in dates)
            or PROBES[market] not in data
            or any(row[0] in strategy.config["codes"] for row in db.execute(
                "SELECT DISTINCT symbol FROM corporate_events WHERE ex_date BETWEEN ? AND ?",
                (dates[0], dates[-1]),
            ))
        ):
            return dict(status="unknown", reason="action_or_missing_market_data", rows=[])
        actual_plans = _plans(db, aid)
        observed = defaultdict(list)
        for item in json.loads(row["records"]):
            observed[item["when"][:10]].append(item)
        journal = json.loads(row["daily"])
        rows = []
        with closing(sqlite3.connect(":memory:")) as scratch:
            lab = Ledger(scratch)
            created = datetime.fromisoformat(link["opened"])
            local = lab.create(
                "Local branch",
                account["base_currency"],
                initial["cash"],
                created,
                request_id="control",
                opening=opening,
                automatic=False,
            )
            for table, columns in (("shadow_flows", "day,amount"), ("shadow_assets", "day,cash,moves")):
                for transfer in db.execute(f"SELECT {columns} FROM {table} WHERE account_id=?", (aid,)):
                    params = ",".join("?" for _ in range(len(transfer) + 1))
                    scratch.execute(f"INSERT INTO {table}(account_id,{columns}) VALUES({params})", (local, *transfer))

            def step(current, parameter=None):
                day = current.day.isoformat()
                frozen = dict(lab.account(local))
                if parameter:
                    cfg = json.loads(frozen["strategy_config"])
                    cfg["signal_parameters"]["model"][parameter] = request.value
                    frozen["strategy_config"] = encode(cfg)
                timeline = [
                    (stamp, MARKETS.index(market), phase, current)
                    for stamp, phase in [(current.opens, "open"), (current.closes, "close")]
                ]
                outcome = _process(
                    lab,
                    frozen,
                    [market],
                    timeline,
                    data,
                    current.opens,
                    current.closes + READY_DELAY + timedelta(seconds=1),
                    False,
                    None,
                    {current.day: baskets[day][0]},
                    historical=True,
                )
                if outcome.status != "settled":
                    raise ValueError(outcome.reason or "pending_settlement")
                rec = _trace(scratch, local, day)
                event = scratch.execute("SELECT detail FROM events WHERE account_id=? AND code='personal_plan' "
                                        "ORDER BY id DESC LIMIT 1", (local,)).fetchone()
                if not event or json.loads(event[0])["day"] != day:
                    raise ValueError("missing_session_plan")
                rec["targets"] = json.loads(event[0])["weights"]
                return rec

            with lab.transaction():
                control = {}
                for day in dates:
                    if day == start:
                        scratch.execute("SAVEPOINT fork")
                    simulated = step(session(market, date.fromisoformat(day)))
                    expected = dict(_trace(db, aid, day), targets=actual_plans.get(day))
                    if simulated != expected:
                        return dict(
                            status="unknown",
                            reason="baseline_mismatch",
                            date=day,
                            fields=[k for k in expected if expected[k] != simulated[k]],
                            rows=[],
                        )
                    control[day] = simulated
                scratch.execute("ROLLBACK TO fork")
                scratch.execute("RELEASE fork")
                for day in dates[dates.index(start) :]:
                    changed = step(session(market, date.fromisoformat(day)), request.parameter)
                    base = control[day]
                    same = _units(observed[day])
                    for name, record in (("control", base), ("scenario", changed)):
                        positions = record["positions"]
                        units = _units([dict(r, qty=r["filled"]) for r in record["orders"] if r["filled"]])
                        delta = sum(abs(units[k] - same[k]) for k in units.keys() | same.keys())
                        rows.append(
                            dict(
                                date=day,
                                path=name,
                                unit_gap=delta,
                                position_match=positions == {s: p["qty"] for s, p in journal[day]["positions"].items()},
                                cash_gap=float(decimal(record["cash"]) - decimal(journal[day]["cash"])),
                                **record,
                            )
                        )
        return dict(
            status="replayed",
            anchor=result["anchor"],
            date=start,
            through=result["through"],
            journal_version=request.journal_version,
            version=request.version,
            parameter=request.parameter,
            before=before,
            after=request.value,
            rows=rows,
            first_changed=next(
                (
                    a["date"]
                    for a, b in zip(rows[::2], rows[1::2])
                    if any(a[k] != b[k] for k in ("targets", "orders", "cash", "positions"))
                ),
                None,
            ),
            first_gap_reduced=rows[1]["unit_gap"] < rows[0]["unit_gap"],
            intent="unknown",
        )
