"""Walk-forward imitation tests using actual fills from the shared paper ledger."""

from datetime import timedelta
import json

from src.paper.binding import Binding, _store
from src.paper.calendar import MARKETS, PROBES, session, next_session, READY_DELAY
from src.paper.fees import decimal
from src.paper.ledger import Ledger, encode
from src.paper.personal import SOURCE, observations
from src.paper.prices import Bar, Instrument
from src.paper.settle import _process
from src.paper.strategy import Strategy

from .learner import evaluate, fit
from .study import Study


def strategy_for(model, start, end, amount):
    """Package the exact accepted rules for the standard backtest runner.

    Args:
        model: Frozen parameters, including benchmark and tradable universe.
        start: First warmup bar.
        end: Last observation.
        amount: Opening NAV.

    Returns:
        The immutable source and configuration.
    """
    config = {
        "engine": "daily",
        "interval": "1D",
        "start_date": start,
        "end_date": end,
        "codes": sorted(set(model["universe"]) | {model["benchmark"]}),
        "signal_parameters": {"model": model},
        "initial_cash": amount,
        "position_adjustment": "hold",
        "benchmark": model["benchmark"],
    }
    if model.get("hk_lot_sizes"):
        config["hk_lot_sizes"] = model["hk_lot_sizes"]
    return Strategy(SOURCE, encode(config))


def replay(study: Study, model, begin, end, *, instruments=None, matched=False, diagnostics=None):
    """Run a frozen validation window on the same execution path as future simulation.

    Args:
        study: Reconstructed account with market observations.
        model: Rules learned before the window.
        begin: First validation session.
        end: Exclusive last validation boundary.
        diagnostics: Optional list receiving skipped minimum-size orders.
        matched: Seed historical review from actual inventory and external flows.
        instruments: Verified production metadata, or fixture metadata for offline tests.

    Returns:
        Eligible real entries, actual simulated fill buckets and portfolio observations.
    """
    dates = study.dates[begin:end]
    market = study.market
    ccy = {"cn_a": "CNY", "us": "USD", "hk": "HKD"}[market]
    amount = study.ledger[study.dates[begin - 1].date().isoformat()]["nav"]
    if amount <= 0:
        raise ValueError("nonpositive_validation_nav")
    days = [d.date() for d in dates]
    strategy = strategy_for(
        model, study.frames[study.benchmark].index[0].date().isoformat(), days[-1].isoformat(), amount
    )
    symbols = strategy.config["codes"]
    data = {}
    for code in symbols:
        frame = study.frames[code].loc[: dates[-1], ["open", "high", "low", "close", "volume"]]
        data[code] = {
            d.date(): Bar(d.date(), *map(decimal, values), "validation")
            for d, *values in frame.itertuples(name=None)
        }
    data.setdefault(PROBES[market], data[study.benchmark])
    if instruments is None:
        instruments = {s: Instrument(s, market, ccy, None, s == study.benchmark) for s in symbols}
    observed = observations(model, study.signals, days)
    if study.actions:
        for i, day in enumerate(days):
            prior = study.dates[begin + i - 1]
            observed[day]["marks"] = {
                c: float(study.frames[c].at[prior, "close"]) for c in observed[day]["marks"]
            }
    timeline = []
    for day in days:
        current = session(market, day)
        if current is None:
            raise ValueError("calendar_mismatch")
        timeline.extend(
            [
                (current.opens, MARKETS.index(market), "open", current),
                (current.closes, MARKETS.index(market), "close", current),
            ]
        )
    start = timeline[0][-1].commitment - timedelta(seconds=1)
    finish = timeline[-1][0] + READY_DELAY
    with Ledger.open(":memory:") as ledger:
        opening = Binding(
            strategy,
            "validation",
            tuple(instruments[s] for s in symbols),
            "builtin",
            days[0],
            observed[days[0]],
        )
        if matched:
            from .comparison import _inventory, _Mirror

            anchor = study.dates[begin - 1].date().isoformat()
            marks = study.ledger[anchor]
            held = _inventory(
                model, {d: r for d, r in study.ledger.items() if d <= anchor}, marks, study.actions
            )
            row = {"market": market, "through": anchor, "source_id": "validation", "version": strategy.digest}
            opening = _Mirror(row, opening, marks, held, row)
            amount = marks["cash"]
        aid = ledger.create("validation", ccy, amount, start, request_id="validation", opening=opening)
        account = ledger.account(aid)
        with ledger.transaction() as db:
            for ex, events in study.actions.items():
                for code, terms in events.items():
                    db.execute(
                        "INSERT INTO corporate_events VALUES(?,?,?,?,?,?)",
                        (code, ex, terms["ratio"], terms["cash"], "verified", ex),
                    )
            for day in days:
                if matched and (
                    study.ledger[day.isoformat()]["flow"] or study.ledger[day.isoformat()].get("transfers")
                ):
                    mark = study.ledger[day.isoformat()]
                    flow = mark["flow"]
                    if mark.get("transfers"):
                        db.execute(
                            "INSERT INTO shadow_assets VALUES(?,?,?,?)",
                            (aid, day, mark["cash_flow"], encode(mark["transfers"])),
                        )
                    db.execute(
                        "INSERT INTO shadow_flows(account_id,day,amount) VALUES(?,?,?)",
                        (aid, day.isoformat(), str(flow)),
                    )
                _store(db, account, strategy.digest, day, observed[day], "builtin", start)
            targets = {
                d: r
                for d, r in zip(
                    days, db.execute("SELECT * FROM strategy_targets ORDER BY session_date"), strict=True
                )
            }
            result = _process(ledger, account, [market], timeline, data, start, finish, False, None, targets)
            if result.status != "settled":
                raise ValueError(result.reason)
        if diagnostics is not None:
            diagnostics.extend(
                json.loads(r[0])
                for r in db.execute("SELECT detail FROM events WHERE code='below_minimum' ORDER BY id")
            )
        buckets = []
        ordinals = {d.isoformat(): i for i, d in enumerate(days)}
        for row in db.execute("SELECT detail FROM events WHERE code='personal_entries' ORDER BY id"):
            event = json.loads(row[0])
            buckets.append((ordinals[event["day"]], event["pool"], event["buys"]))
        actual = [
            (i, c)
            for i, d in enumerate(days)
            for c in study.ledger[d.isoformat()]["entries"]
            if study.universe[c] < d.isoformat()
        ]
        query = "SELECT * FROM nav ORDER BY date"
        if matched:
            query = """SELECT n.*, h.marks AS closing_marks FROM nav n
                       LEFT JOIN nav_holdings h USING(account_id,date) ORDER BY n.date"""
        nav = [dict(r) for r in db.execute(query)]
        fills = [
            dict(r)
            for r in db.execute("""SELECT f.session_date, symbol, side, f.qty, price, fee
                 FROM fills f JOIN orders o ON f.order_id=o.id ORDER BY fill_instant,symbol""")
        ]
        return actual, buckets, nav, fills


def learn(study: Study, *, instruments=None, hk_lot_sizes=None) -> dict:
    """Require two consecutive calendar quarters with successful held-out imitation.

    Args:
        study: Input data for one market and source.
        hk_lot_sizes: Explicit board lots for Hong Kong studies.
        instruments: Metadata used for validation matching.

    Returns:
        Diagnostics on both quarters. A strategy is published only on success.
    """
    # A refresh can append trades after both completed quarters. Keep the
    # evidence for reconciliation, but never publish from an unfunded journal.
    invalid = next((day.date().isoformat() for day in sorted(study.unfunded)
                    if study.ledger[day.date().isoformat()]["entries"]), None)
    periods = study.dates.to_period("Q")
    reports = []
    model = None
    latest = periods[-1]
    if next_session(study.market, study.dates[-1].date() + timedelta(days=1)).day <= latest.end_time.date():
        latest -= 1
    for quarter in (latest - 1, latest):
        end = int((periods <= quarter).sum())
        report = {"quarter": str(quarter), "passed": False}
        try:
            if invalid:
                raise ValueError(f"journal_nonpositive_capital: {invalid}")
            if not (periods == quarter).any():
                raise ValueError("missing_quarter")
            candidate, valid = fit(study, end)
            candidate["universe"] = {
                c: d for c, d in study.universe.items() if d <= study.dates[end - 1].date().isoformat()
            }
            if hk_lot_sizes:
                candidate["hk_lot_sizes"] = hk_lot_sizes
            actual, buckets, _, _ = replay(study, candidate, valid, end, instruments=instruments)
            report.update(evaluate(actual, buckets))
            report.update(
                train_end=candidate["train_end"],
                test_start=study.dates[valid].date().isoformat(),
                test_end=study.dates[end - 1].date().isoformat(),
            )
            model = candidate
        except ValueError as exc:
            report["reason"] = str(exc)
        reports.append(report)
    accepted = all(row["passed"] for row in reports)
    if accepted:
        model["signal_start"] = study.dates[-1].date().isoformat()
    return {"accepted": accepted, "quarters": reports, "model": model if accepted else None}
