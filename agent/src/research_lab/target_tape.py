"""Project one authenticated daily target series onto US equity observations."""

import csv
from dataclasses import replace
from io import StringIO
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

from src.paper.calendar import local_day, next_session, session
from src.paper.fees import decimal
from src.paper.ledger import Ledger
from src.research_lab.funding import _Sleeve
from src.research_lab.provenance import evidence_json, _file, check_source_card


def _resize(source, pin, code, openings):
    """Rebuild the opening basket from weights, native bars and initial cash."""
    targets = {}
    last = max(openings)
    with Ledger.open(":memory:") as ledger:
        sleeve = _Sleeve(ledger, source, pin, 1)
        db, cash = ledger.connection, sleeve.initial
        with ledger.transaction():
            for current in sleeve.sessions:
                day = current.day
                if day > last:
                    break
                held = db.execute(
                    "SELECT COALESCE(sum(qty),0) FROM positions WHERE account_id=? AND symbol=?",
                    (sleeve.aid, code),
                ).fetchone()[0]
                # One unlevered US account. No previous market marks or
                # independently funded accounts enter this allocation.
                # Only the opening auction uses the minute price. Keep its cash
                # and fills, but never feed that price into tomorrow's signal.
                bar = sleeve.bars[code][day]
                if openings.get(day) is not None:
                    sleeve.bars[code][day] = replace(bar, open=decimal(openings[day]))
                try:
                    delta, _, _ = sleeve.process("open", current, current.opens, cash, cash, 0)
                finally:
                    sleeve.bars[code][day] = bar
                cash += delta
                if day in openings:
                    order = db.execute(
                        "SELECT side,qty FROM orders WHERE account_id=? AND session_date=? AND symbol=?",
                        (sleeve.aid, str(day), code),
                    ).fetchone()
                    if order:
                        targets[day] = held + order["qty"] * (1 if order["side"] == "buy" else -1)
                delta, _, _ = sleeve.process("close", current, current.closes, cash, cash, 0)
                cash += delta
    return targets


def project_targets(request, source, pin):
    """Recompute minute orders independently of the verified daily order journal.

    Args:
        request: USD observations without hand-written targets.
        source: Resolved run directory.
        pin: Report hash captured at submission.

    Returns:
        A tape with share targets and decision timestamps on eligible sessions.

    Raises:
        ValueError: Unverified, incomplete, unsupported or ambiguous inputs.
    """
    from backtest.engines._market_hooks import strip_local_prefix

    check_source_card(source, pin)
    raw = _file(source, "run_card.json").read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Changed target run")
    card = evidence_json(raw)
    hashes = {r["path"]: r["sha256"] for r in card["artifacts"]}

    def read(name):
        data = _file(source, name).read_bytes()
        if sha256(data).hexdigest() != hashes.get(name):
            raise ValueError(f"Unverified input {name}")
        return data

    config = evidence_json(read("config.json"))
    code = request.symbol.upper() + ".US"
    if (
        config.get("engine", "daily") != "daily"
        or config.get("interval", "1D") != "1D"
        or card.get("signal_timing", {}).get("engine_delay_bars") != 1
        or code not in {strip_local_prefix(c) for c in config["codes"]}
    ):
        raise ValueError("Choose a next-session daily run containing this US equity")
    # _resize opens a pinned sleeve and verifies its Alpha or Python inputs.
    if not config.get("cash_execution"):
        raise ValueError("Choose a daily cash run for independent minute sizing")
    if decimal(config["initial_cash"]) != decimal(request.initial_cash):
        raise ValueError("Use the pinned portfolio initial_cash")
    marks = {}
    for record in csv.DictReader(StringIO(read("artifacts/account.csv").decode())):
        if record["provisional"] != "0" or record["date"] in marks:
            raise ValueError("Require unique confirmed daily holdings")
        marks[record["date"]] = sum(p["qty"] for p in json.loads(record["marks"]) if p["symbol"] == code)
    parents = {}
    for line in read("artifacts/execution.jsonl").splitlines():
        order = json.loads(line)
        if order["symbol"] != code:
            continue
        if "submitted" not in order or order["day"] in parents:
            raise ValueError("Regenerate the cash run with unique opening parent orders")
        parents[order["day"]] = order

    seen, tape, schedule = set(), [], {}
    openings, sessions = {}, []
    for row in request.observations:
        instant = datetime.fromtimestamp(row.at // 10**9, UTC)
        day = local_day("us", instant)
        current = session("us", day)
        if not current or not current.opens <= instant < current.closes or str(day) not in marks:
            raise ValueError(f"Observation outside the selected US session or run on {day}")
        sessions.append(current)
        openings.setdefault(day, row.open if row.at == int(current.opens.timestamp()) * 10**9 else None)
    resized = _resize(source, pin, code, openings)
    opening = None
    for row, current in zip(request.observations, sessions, strict=True):
        day = current.day
        if day not in seen:
            if seen and next_session("us", max(seen) + timedelta(days=1)).day != day:
                raise ValueError("Supply consecutive market sessions for target replay")
            if any(a["day"] == str(day) and a["symbol"] == code for a in config.get("corporate_actions", [])):
                raise ValueError("Split the tape at the ex-date and use the daily ledger for corporate actions")
            prior = max((d for d in marks if d < str(day)), default=None)
            if opening is None:
                opening = marks[prior] if prior else 0
            seen.add(day)
        stamp = int(current.opens.timestamp()) * 10**9
        # The cross-sectional opening book is unknown at the auction itself.
        if row.at > stamp and day not in schedule:
            parent = parents.get(str(day))
            qty = parent["submitted"] * (1 if parent["side"] == "buy" else -1) if parent else 0
            schedule[day] = dict(
                at=row.at,
                day=str(day),
                submitted=qty,
                sizing_source="observed_open" if openings[day] is not None else "frozen_open",
                daily_open=parent.get("open") if parent else None,
                daily_fill=parent["filled"] if parent else 0,
                daily_price=parent.get("price") if parent else None,
                daily_fee=parent.get("fee") if parent else None,
            )
            if day in resized:
                row = row.model_copy(update=dict(target=resized[day], decided_at=stamp))
        tape.append(row)
    if schedule.keys() != seen:
        raise ValueError("Supply at least one post-open observation for each session")
    projected = request.model_copy(update={"observations": tape})
    projected._opening = opening
    projected._parents = {r["at"]: r for r in schedule.values()}
    return projected
