"""Cross-sectional allocations sharing a single isolated Paper ledger."""

from collections import defaultdict
from datetime import date, datetime, UTC, timedelta
from decimal import Decimal
from types import SimpleNamespace
import json
from pydantic import Field
from src.paper import corporate, orders, booking
from src.paper.prices import Instrument, Bar
from src.paper.fees import money, decimal, calculate, snapshot
from src.paper.calendar import session, sale_release, next_session
from src.paper.fill import decide
from src.paper.ledger import Ledger
from src.portfolio.review_flows import Flow
from .panel import resolve
from .panel_trial import RULE
from .updates import Test, passed
from .thesis_case import _Model, Text, _ref
from .store import idea_definition_sha256
from .trained import digest

SCHEMA = "basket-replay/v1"


class Sleeve(_Model):
    revision: Text
    rank_by: Text
    top_n: int = Field(ge=1, le=100)
    share: float = Field(gt=0, le=1, description="Fraction of account capital assigned to this rule. Shares must "
                         "sum to 1. For one rule use share=1 and set the invested fraction on panel-rule.weight.")
    descending: bool = True
    pause: str = ""


class Payment(_Model):
    symbol: Text
    source: Text
    day: date
    pay: date
    amount: float = Field(gt=0)


class Conversion(_Model):
    day: date
    old_symbol: Text
    new_symbol: Text
    ratio: float = Field(gt=0)
    source: Text


class Request(_Model):
    exit_plan: str = Field("", description="Optional immutable note revision frozen BEFORE this local replay. "
        "First save a note bound to idea_id with JSON body {schema:'basket-exit-plan/v1',panel,rules:[one rule revision],"
        "symbol,entry_day,quantity,sessions,phase:'open',fee_schedule:'legacy_v1' or 'engine',source}. "
        "Use a single-stock panel, one sleeve share=1/top_n=1. This is a new local historical research plan, "
        "not proof the rule existed on the historical trading date. Do not attach it to an old result.")
    exit_on: date | None = Field(None, description="Explicit local early/late-exit scenario against exit_plan. "
        "Original planned exit stays entry_day plus sessions exchange sessions, at open. Omit to execute the plan.")
    conversions: list[Conversion] = Field(default_factory=list, max_length=100)
    margin: float = Field(ge=0, default=0)
    panel: Text
    rules: list[Sleeve] = Field(min_length=1, max_length=8)
    through: date
    cash: float = Field(gt=0)
    reserve: float = Field(default=0, ge=0)
    participation: float = Field(gt=0, le=1)
    lag: int = Field(default=1, ge=0, le=10)
    previous: str = ""
    compare: str = ""
    flows: list[Flow] = Field(default_factory=list, max_length=100)
    dividends: list[Payment] = Field(default_factory=list, max_length=100)


def allocate(orders, filled):
    """Cross at the same open first. Assign external fills FIFO by pinned sleeve order."""
    cross = min(sum(max(0, v) for v in orders), sum(max(0, -v) for v in orders))
    left = {1: cross, -1: cross}
    if filled * sum(orders) < 0 or abs(filled) > abs(sum(orders)):
        raise ValueError("net fill exceeds demand")
    out = []
    for q in orders:
        side = 1 if q >= 0 else -1
        internal = side * min(abs(q), left[side])
        left[side] -= abs(internal)
        external = side * min(abs(q - internal), abs(filled)) if side * filled > 0 else 0
        filled -= external
        out.append(dict(internal=internal, external=external, remaining=q - internal - external))
    return out


def select(rows, sleeve, rule, prior, missing, members):
    import pandas as pd
    from src.factors.portfolio import top_weights

    ranked = {}
    withheld = {}
    checks = [Test.model_validate(t) for t in rule["tests"]]
    for symbol in sorted(members):
        r = rows.get(symbol)
        if r and r["member"] == 0:
            continue
        if not r or r["member"] is None or any(r.get(k) is None for k in [sleeve.rank_by] + [t.metric for t in checks]):
            withheld[symbol] = missing
        elif all(passed(t, r[t.metric]) for t in checks):
            ranked[symbol] = r[sleeve.rank_by] * (1 if sleeve.descending else -1)
    if missing == "pause" and withheld:
        return prior, withheld
    scores = pd.DataFrame([ranked])
    weights = top_weights(scores, sleeve.top_n).iloc[0].to_dict() if ranked else {}
    kept = {k: v for k, v in prior.items() if k in withheld and missing == "hold"}
    slots = max(0, sleeve.top_n - len(kept))
    leaders = sorted((k for k, v in weights.items() if v), key=lambda k: -ranked[k])[:slots]
    return {**kept, **{k: weights[k] * rule["weight"] for k in leaders}}, withheld


def book(ledger, aid, symbol, bar, current, prior, price, qty, side, params, available):
    """Use Paper admission, fee schedule, exchange fill checks and lot booking once per net order."""
    inst = Instrument(symbol, "us", "USD", None, False)
    decision = decide(inst, side, "open", None, bar, None)
    if decision.reason or not qty:
        return 0, Decimal(0), decision.reason or "volume"
    if side == "buy":

        def fits(n):
            fee = calculate(params, "us", current.day, side, n, price, is_etf=False).total
            return n * price + fee <= available

        lo, hi = 0, qty
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fits(mid):
                lo = mid
            else:
                hi = mid - 1
        qty = lo
        if not qty:
            return 0, Decimal(0), "cash"
    quotes = SimpleNamespace(read=lambda *a, **kw: {symbol: {prior.day: SimpleNamespace(close=price)}})
    ticket = orders.submit(
        ledger,
        quotes,
        aid,
        symbol=symbol,
        side=side,
        qty=qty,
        as_of=prior.closes + timedelta(minutes=20),
        client_order_id=digest([symbol, str(current.day)]),
        metadata=lambda *a: inst,
    )
    if not ticket.order_id:
        return 0, Decimal(0), ticket.reason
    db = ledger.connection
    order = dict(
        db.execute("SELECT * FROM orders WHERE id=?", (ticket.order_id,)).fetchone(),
        market="us",
        currency="USD",
        is_etf=False,
    )
    if order["session_date"] != str(current.day) or order["phase"] != "open":
        raise ValueError("non-contiguous execution window")
    if not booking.book(ledger, ledger.account(aid), order, current.day, current.opens, decision.price, bar.source):
        raise ValueError("booking failed")
    entry = db.execute("SELECT qty,fee FROM fills WHERE order_id=?", (ticket.order_id,)).fetchone()
    return entry[0] * (1 if side == "buy" else -1), decimal(entry[1]), None


def distribute(amount, shares):
    values = [money(amount * decimal(v)) for v in shares]
    # Allocate the residual only to a participating sleeve, including on partial fills.
    values[max(range(len(shares)), key=lambda i: abs(shares[i]))] += amount - sum(values)
    return values


def audit(store, idea, revision):
    """Verify one selected local basket's complete saved prefix without writing it.

    Args:
        store: Owning project store.
        idea: Strategy authorized for the selected revision.
        revision: Exact basket-replay revision, including its recorded cutoff.

    Returns:
        A compact evidence summary. Costs are the original local simulation's
        bookings; this does not authenticate a brokerage statement. Corporate
        cash includes the complete prefix totals and at most six change dates.
        Accrued rights remain distinct from paid, available cash.
    """
    from .risk_rules import _basket_records

    document, config, checkpoints, _ = _basket_records(store, idea, revision, idea_definition_sha256(idea))
    original = document["result"]
    external = internal = partial = 0
    fees = flows = Decimal(0)
    first_partial = first_cross = first_paused = first_blocked = None
    corporate_rows = []
    paid_by_source = [Decimal(0) for _ in config.rules]
    previous_receivable = Decimal(0)
    peak_receivable = Decimal(0)
    payment_fields_complete = True
    first_receivable = first_payment = None
    for day, point in sorted(checkpoints.items()):
        row = point["out"]
        sleeves = row["sleeves"]
        holds = defaultdict(int)
        for sleeve in sleeves:
            for symbol, qty in sleeve["holdings"].items():
                holds[symbol] += qty
            if sleeve["paused"] and first_paused is None:
                first_paused = dict(day=day, revision=sleeve["revision"])
            if sleeve["blocked"] and first_blocked is None:
                first_blocked = dict(day=day, revision=sleeve["revision"], reasons=sleeve["blocked"])
        if dict(holds) != row["holdings"]:
            raise ValueError("basket inventory allocation does not reconcile")
        for field, column in (("cash", "cash"), ("nav", "nav"), ("fees", "fee")):
            if money(sum((decimal(s[field]) for s in sleeves), Decimal(0))) != money(decimal(row[column])):
                raise ValueError("basket " + field + " allocation does not reconcile")
        accrued = sum((decimal(v) for _, _, v in point["accruals"]), Decimal(0))
        source_cash = []
        for i, sleeve in enumerate(sleeves):
            receivable = sum((decimal(v) for _, owner, v in point["accruals"] if owner == i), Decimal(0))
            paid = decimal(sleeve["dividend"]) if "dividend" in sleeve else None
            payment_fields_complete &= paid is not None
            if paid is not None:
                paid_by_source[i] += paid
            source_cash.append(dict(revision=sleeve["revision"], receivable_usd=float(receivable),
                                    paid_usd=float(paid) if paid is not None else None))
        paid_today = sum((decimal(s["paid_usd"]) for s in source_cash), Decimal(0)) if all(
            s["paid_usd"] is not None for s in source_cash) else None
        if accrued > 0 and first_receivable is None:
            first_receivable = day
        if paid_today and first_payment is None:
            first_payment = day
        if accrued != previous_receivable or paid_today or (paid_today is None and not corporate_rows):
            corporate_rows.append(dict(day=day, receivable_usd=float(accrued),
                                       paid_usd=float(paid_today) if paid_today is not None else None,
                                       sources=source_cash))
        previous_receivable = accrued
        peak_receivable = max(peak_receivable, accrued)
        value = sum((decimal(q) * decimal(point["marks"][symbol]) for symbol, q in holds.items()), Decimal(0))
        if money(value + decimal(row["cash"]) + accrued) != money(decimal(row["nav"])):
            raise ValueError("basket asset and receivable valuation does not reconcile")
        fees += decimal(row["fee"])
        flows += decimal(row["flow"])
        if sum((decimal(t.get("fee", 0)) for t in row["fills"]), Decimal(0)) != decimal(row["fee"]):
            raise ValueError("basket external fees do not reconcile")
        for trade in row["fills"]:
            allocated = trade.get("allocation", [])
            if allocated and (
                sum(a["internal"] for a in allocated) != 0
                or sum(a["external"] for a in allocated) != trade["filled"]
                or any(a["internal"] + a["external"] + a["remaining"] != q
                       for a, q in zip(allocated, trade["requested"], strict=True))
                or sum((decimal(a["fee"]) for a in allocated), Decimal(0)) != decimal(trade["fee"])
            ):
                raise ValueError("basket net-order allocation does not reconcile")
            external += bool(trade.get("filled"))
            crossed = any(a["internal"] for a in allocated)
            internal += crossed
            if crossed and first_cross is None:
                first_cross = dict(day=day, **trade)
            remaining = any(a["remaining"] for a in allocated) or any(trade.get("remaining", []))
            if remaining:
                partial += 1
                if first_partial is None:
                    first_partial = dict(day=day, **trade)
    return dict(status="verified", scope=original["scope"], account=original["account"],
                revision=revision, version=original["version"], through=original["through"],
                currency="USD", precision="USD ledger cents", sessions=len(checkpoints),
                inventory="matched", cash="matched", nav="matched", fees="matched", allocation="matched",
                fees_usd=float(fees), net_flow_usd=float(flows), external_fills=external,
                internal_crosses=internal, partial_fills=partial, first_partial=first_partial, first_cross=first_cross,
                first_paused=first_paused, first_blocked=first_blocked,
                fee_basis="original_" + (original.get("exit_plan") or {}).get("fee_schedule", "engine") + "_schedule_not_broker_receipts",
                corporate_events=dict(dividends=len({(d.symbol, d.day) for d in config.dividends}),
                                      supplied_dividends=len(config.dividends), conversions=len(config.conversions),
                                      coverage="provided_events_only"),
                corporate_cash=dict(scope=original["scope"], environment="local_simulation", currency="USD",
                                    receivables_are_available_cash=False,
                                    paid_usd=float(sum(paid_by_source)) if payment_fields_complete else None,
                                    remaining_receivable_usd=float(previous_receivable),
                                    peak_receivable_usd=float(peak_receivable),
                                    first_receivable=first_receivable, first_payment=first_payment,
                                    sources=[dict(revision=s.revision,
                                                  paid_usd=float(paid_by_source[i]) if payment_fields_complete else None,
                                                  remaining_receivable_usd=(corporate_rows[-1]["sources"][i]["receivable_usd"]
                                                                            if corporate_rows else 0.0))
                                             for i, s in enumerate(config.rules)],
                                    rows=corporate_rows[:6], rows_count=len(corporate_rows),
                                    rows_truncated=len(corporate_rows) > 6),
                gaps=["corporate_action_coverage_not_established"])


def replay(store, idea, data, *, _scenario=None):
    from src.research_lab.funding import settlement_lag

    d = Request.model_validate_json(json.dumps(data))
    unique = {}
    for dividend in d.dividends:
        if unique.setdefault((dividend.symbol, dividend.day), dividend) != dividend:
            raise ValueError("conflicting dividend terms")
    d.dividends = list(unique.values())
    definition = idea_definition_sha256(idea)
    shares = [s.share for s in d.rules]
    if idea.kind != "strategy" or abs(sum(shares) - 1) > 1e-9 or len({s.revision for s in d.rules}) != len(shares):
        raise ValueError("choose distinct sleeves and allocate once: all shares must sum to 1. For a single "
                         "strategy use share=1. Set the invested fraction on panel-rule.weight (0.3 for 30%) "
                         "and pin that revision; do not change the user's target to make shares add up.")
    doc, rows = resolve(store, idea, d.panel)
    from .panel import execution_compatible

    execution_compatible(doc, {r["symbol"] for r in rows if r["day"] <= str(d.through)})
    from .basket_exit import load_plan, retained_proof

    exit_plan = load_plan(store, idea, d, rows)
    if exit_plan and _scenario is not None:
        raise ValueError("Use the frozen fixed-share plan and explicit exit_on for its local scenario; do not mix weight interventions.")
    settings = doc["input"]
    protected = decimal(d.reserve) + decimal(d.margin)
    if settings["membership"] != "historical" or protected > decimal(d.cash):
        raise ValueError("historical membership and available cash required")
    days = defaultdict(dict)
    for r in rows:
        if r["day"] <= str(d.through):
            if not r["symbol"].endswith(".US") or r["symbol"] in days[r["day"]]:
                raise ValueError("use a single US window")
            days[r["day"]][r["symbol"]] = r
    dates = sorted(days)
    if not dates or dates[-1] != str(d.through) or session("us", d.through).closes > datetime.now(UTC):
        raise ValueError("choose a completed session")
    rules = []
    pauses = []
    for s in d.rules:
        result = json.loads(_ref(store, idea, s.revision, RULE).content)["result"]
        if result["definition"] != definition or result["panel"] != d.panel and not d.previous:
            raise ValueError("select a matching rule version")
        if s.rank_by not in ("surprise", "fundamental", "estimate", "event", "close", "volume", *settings.get("metrics", {})):
            raise ValueError("unknown ranking field. Use close, volume or a declared panel metric.")
        rules.append(result["rule"])
        stopped = set()
        if s.pause:
            stop = json.loads(_ref(store, idea, s.pause, "cooldown/v1").content)["result"]
            if stop["definition"] != definition:
                raise ValueError("different strategy")
            basis = stop.get("basis")
            if basis is not None:
                original = json.loads(_ref(store, idea, basis.get("revision"), SCHEMA).content)
                source = original["result"]
                if (
                    basis.get("schema") != SCHEMA
                    or basis.get("rule") != s.revision
                    or basis.get("version") != source["version"]
                    or basis.get("account") != source["account"]
                    or basis.get("through") != source["through"]
                    or basis.get("scope") != source["scope"]
                    or original["input"]["panel"] != d.panel
                    or source["definition"] != definition
                    or s.revision not in [r["revision"] for r in original["input"]["rules"]]
                ):
                    raise ValueError("select risk observations from this rule and frozen basket version")
            stopped = {r["day"] for r in stop["rows"] if r["status"] == "paused"}
            for row in stop["rows"]:
                # The ledger can continue after the last explicit risk observation.
                periods = max(row["reasons"].values(), default=0)
                for day in dates:
                    if day <= row["day"] or periods <= 1:
                        continue
                    if result["rule"]["cadence"] == "monthly" and not next(iter(days[day].values()))["month_end"]:
                        continue
                    stopped.add(day)
                    periods -= 1
            if result["rule"]["cadence"] == "monthly":
                # Move each blocked month-end signal to its actual opening auction.
                stopped.update(
                    str(next_session("us", date.fromisoformat(decided) + timedelta(days=1)).day)
                    for decided in list(stopped)
                    if decided in days and next(iter(days[decided].values()))["month_end"]
                )
        pauses.append(stopped)
    params = d.model_dump(mode="json", exclude={"through", "panel", "previous", "compare", "exit_plan", "exit_on"})
    if d.exit_plan:
        params["exit_plan"] = d.exit_plan
        if d.exit_on:
            params["exit_on"] = str(d.exit_on)
    version = digest([params, definition])
    reference = None
    if _scenario is not None:
        from .risk_rules import _basket_records

        _, _, reference, _ = _basket_records(store, idea, _scenario["basis"], definition)
        source = json.loads(_ref(store, idea, _scenario["basis"], SCHEMA).content)
        if (
            d.previous or d.compare
            or _scenario["kind"] not in ("control", "manual", "hold")
            or _scenario["day"] not in days
            or len(_scenario["weights"]) != len(d.rules)
            or any(w < 0 or w > 1 for w in _scenario["weights"])
            or source["result"]["version"] != version
            or source["result"]["panel"] != d.panel
            or source["result"]["through"] != str(d.through)
            or source["result"]["definition"] != definition
        ):
            raise ValueError("keep the original basket version, window, cash and execution terms")
    prior = json.loads(_ref(store, idea, d.previous, SCHEMA).content)["result"] if d.previous else None
    if prior and (
        version != prior["version"]
        or d.panel != prior["panel"]
        and settings.get("previous") != prior["panel"]
        or dates[-1] < prior["through"]
    ):
        raise ValueError("require a successor panel and unchanged rules")
    mode = "paper_replay" if d.compare else "historical_replay"
    if _scenario is not None:
        mode = "counterfactual_replay"
    if prior and prior["scope"] != mode:
        raise ValueError("keep historical and local simulation separate")
    key = prior["key"] if prior else digest([idea.idea_id, d.panel, version, mode])
    if _scenario is not None:
        key = digest([key, _scenario])
    folder = store.project_dir(idea.project_id) / "simulation"
    if folder.is_symlink():
        raise ValueError("invalid simulation path")
    folder.mkdir(exist_ok=True)
    path = folder / (key + ".db")
    if path.is_symlink():
        raise ValueError("invalid ledger")
    flows = defaultdict(list)
    ids = set()
    receipts = set()
    for f in d.flows:
        if f.receipt and f.receipt in receipts:
            raise ValueError("duplicate cash receipt")
        receipts.add(f.receipt)
        if f.id in ids or (f.actual_day is None) != (f.actual_usd is None) or f.actual_day and not f.receipt:
            raise ValueError("verify cash receipt")
        ids.add(f.id)
        effective = f.actual_day or f.day
        if not session("us", effective):
            raise ValueError("choose a settlement date")
        flows[str(effective)].append(money(decimal(f.actual_usd if f.actual_day else f.amount_usd)))
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        first = session("us", date.fromisoformat(dates[0]))
        schedule = exit_plan["fee_schedule"] if exit_plan else "engine"
        aid = ledger.create("Research basket", "USD", d.cash, first.opens, request_id=key, automatic=False,
                            fee_schedule=schedule)
        if prior and prior["account"] != aid:
            raise ValueError("missing original ledger")
        charges = snapshot(schedule, "us", {})
        exit_proof = retained_proof(db, aid, exit_plan, create=True, logical_at=first.opens, ledger=ledger)
        history = {
            v["day"]: v
            for e in db.execute("SELECT detail FROM events WHERE kind='basket' ORDER BY id")
            if (v := json.loads(e[0]))
        }
        if prior and prior["through"] not in history:
            raise ValueError("missing checkpoint")
        actions = {}
        for change in d.conversions:
            event_key = (change.old_symbol, str(change.day))
            if actions.setdefault(event_key, change) != change:
                raise ValueError("conflicting split or rename")
            db.execute(
                "INSERT OR IGNORE INTO corporate_events VALUES(?,?,?,?,?,?)",
                (event_key[0], event_key[1], str(change.ratio), "0", change.source, event_key[1]),
            )
        for v in d.dividends:
            if v.pay < v.day or not session("us", v.pay) or not session("us", v.day):
                raise ValueError("check dividend dates")
            db.execute(
                "INSERT OR IGNORE INTO corporate_events VALUES(?,?,?,?,?,?)",
                (v.symbol, str(v.day), "1", str(v.amount), v.source, str(v.day)),
            )
            db.execute(
                "UPDATE corporate_events SET cash_per_share=? WHERE symbol=? AND ex_date=?",
                (str(v.amount), v.symbol, str(v.day)),
            )
            db.execute("INSERT OR IGNORE INTO dividend_dates VALUES(?,?,?)", (v.symbol, str(v.day), str(v.pay)))
        cash = distribute(money(decimal(d.cash)), shares)
        capital = cash.copy()
        positions = [{} for _ in shares]
        targets = [{} for _ in shares]
        accruals = []
        releases = []
        marks = {}
        members = set()
        output = []
        prev = None
        for day in dates:
            current = session("us", date.fromisoformat(day))
            if prev and next_session("us", prev.day + timedelta(days=1)).day != current.day:
                raise ValueError("missing market session")
            items = days[day]
            changes = [v for (sym, stamp), v in actions.items() if day == stamp]
            members.update(items)
            for change in changes:
                if change.old_symbol != change.new_symbol:
                    members.discard(change.old_symbol)
            signature = digest(items)
            if day in history:
                saved = history[day]
                if saved["inputs"] != signature:
                    raise ValueError("changed_history_replay_separately: " + day)
                output.append(saved["out"])
                cash = list(map(decimal, saved["cash"]))
                capital = list(map(decimal, saved["capital"]))
                positions, targets = saved["positions"], saved["targets"]
                marks = {k: decimal(v) for k, v in saved["marks"].items()}
                accruals = [(a, b, decimal(c)) for a, b, c in saved["accruals"]]
                releases = [(a, decimal(b)) for a, b in saved["releases"]]
                prev = current
                continue
            releases = [(a, b) for a, b in releases if a > day]
            flow = sum(flows[day], Decimal(0))
            pending = sum((-v for stamp, values in flows.items() if stamp > day for v in values if v < 0), Decimal(0))
            settled = ledger.cash(aid, "USD") + flow - sum(v for _, v in releases) - protected
            if settled < 0:
                raise ValueError("withdrawal exceeds available funds")
            ledger.set_cash(aid, "USD", ledger.cash(aid, "USD") + flow)
            for i, v in enumerate(distribute(flow, shares)):
                cash[i] += v
                capital[i] += v
            for dividend in d.dividends:
                if str(dividend.day) == day:
                    qs = [p.get(dividend.symbol, 0) for p in positions]
                    if sum(qs):
                        total = money(sum(qs) * decimal(dividend.amount))
                        for i, val in enumerate(distribute(total, [decimal(q) / sum(qs) for q in qs])):
                            accruals.append((str(dividend.pay), i, val))
            corporate.apply(ledger, ledger.account(aid), current, "us", {})
            for change in changes:
                a, b = change.old_symbol, change.new_symbol
                ratio = decimal(change.ratio)
                before = days[str(prev.day)].get(a) if prev else None
                if (
                    not before
                    or b not in items
                    or before["security"] != items[b]["security"]
                    or a != b
                    and (b in marks or a in items)
                ):
                    raise ValueError("verify conversion identity")
                if a != b:
                    db.execute("INSERT OR IGNORE INTO symbols VALUES(?,?,?,?,?)", (b, "us", "USD", None, 0))
                    db.execute(
                        "UPDATE positions SET symbol=?,legacy_symbol=? WHERE account_id=? AND symbol=?", (b, a, aid, a)
                    )
                marks[b] = marks.pop(a) / ratio
                for pos, target in zip(positions, targets):
                    if a in pos:
                        size = pos.pop(a) * ratio
                        if size != int(size):
                            raise ValueError("verify fractional allocation")
                        pos[b] = int(size)
                    if a in target:
                        target[b] = target.pop(a)
            paid = [Decimal(0) for _ in shares]
            for at, i, val in accruals:
                if at <= day:
                    cash[i] += val
                    paid[i] += val
            accruals = [a for a in accruals if a[0] > day]
            trades = []
            fees = [Decimal(0) for _ in shares]
            blocked = [{} for _ in shares]
            if prev:
                requests = defaultdict(lambda: [0] * len(shares))
                for i, pos in enumerate(positions):
                    if not exit_plan and rules[i]["cadence"] == "monthly" and not next(iter(days[str(prev.day)].values()))["month_end"]:
                        continue
                    nav = cash[i] + sum(marks[k] * v for k, v in pos.items())
                    for symbol in ({exit_plan["symbol"]} if exit_plan else set(pos) | set(targets[i])):
                        desired = (exit_plan["quantity"] if exit_plan["entry_day"] <= day < exit_plan["actual_exit_on"] else 0) if exit_plan else None
                        qty = (desired if exit_plan else int(nav * decimal(targets[i].get(symbol, 0)) / marks[symbol])) - pos.get(symbol, 0)
                        gaps = output[-1]["sleeves"][i]["gaps"]
                        if exit_plan and qty > 0 and not output[-1]["signal"][i].get(symbol, 0):
                            blocked[i][symbol] = "entry_rule"
                            continue
                        if (_scenario is not None and _scenario["kind"] == "hold"
                                and str(prev.day) >= _scenario["day"] and symbol == _scenario["symbol"]):
                            if qty:
                                blocked[i][symbol] = "hold_baseline"
                            continue
                        if qty and ("pause" in gaps.values() or gaps.get(symbol) == "hold"):
                            blocked[i][symbol] = "missing"
                            continue
                        if day in pauses[i] and qty > 0:
                            blocked[i][symbol] = "paused"
                            continue
                        requests[symbol][i] = qty
                for symbol, needs in sorted(requests.items(), key=lambda t: (sum(t[1]) > 0, t[0])):
                    if not any(needs):
                        continue
                    r = items.get(symbol)
                    if not r or not r["volume"]:
                        trades.append(dict(symbol=symbol, reason="suspended" if r else "missing", remaining=needs))
                        continue
                    bar = Bar(
                        current.day, *(decimal(r[k]) for k in ("open", "high", "low", "close", "volume")), "panel"
                    )
                    price = bar.open
                    net = sum(needs)
                    filled = 0
                    fee = Decimal(0)
                    reason = None
                    cash_before = ledger.cash(aid, "USD")
                    if net:
                        size = min(abs(net), int(bar.volume * decimal(d.participation)))
                        available = ledger.cash(aid, "USD") - sum(v for _, v in releases) - protected - pending
                        withheld = sum(max(Decimal(0), cash[i]) for i in range(len(shares)) if day in pauses[i])
                        available -= withheld
                        filled, fee, reason = book(
                            ledger,
                            aid,
                            symbol,
                            bar,
                            current,
                            prev,
                            price,
                            size,
                            "buy" if net > 0 else "sell",
                            charges,
                            available,
                        )
                    from src.paper.matching.execution import cash_after_fill

                    booked = cash_before - ledger.cash(aid, "USD")
                    if filled and ledger.cash(aid, "USD") != cash_after_fill(
                        cash_before, "buy" if filled > 0 else "sell", abs(filled), price, fee
                    ):
                        raise ValueError("cash mismatch")
                    if filled < 0:
                        lag = settlement_lag({"1900-01-01": d.lag}, "us", current.day)
                        if lag:
                            releases.append((str(sale_release("us", current, lag).day), -booked))
                    splits = allocate(needs, filled)
                    debits = (
                        distribute(fee, [abs(v["external"] / filled) for v in splits])
                        if filled
                        else [Decimal(0)] * len(shares)
                    )
                    # Opposite internal legs cancel. External consideration follows the exact
                    # net booking, including half-cent ties on buys and sells.
                    amounts = [money((v["internal"] + v["external"]) * price) for v in splits]
                    residual = booked - fee - sum(amounts)
                    if residual:
                        side = "external" if filled else "internal"
                        owner = max(range(len(splits)), key=lambda i: abs(splits[i][side]))
                        amounts[owner] += residual
                    for i, v in enumerate(splits):
                        delta = v["internal"] + v["external"]
                        if delta:
                            positions[i][symbol] = positions[i].get(symbol, 0) + delta
                            if not positions[i][symbol]:
                                del positions[i][symbol]
                        cash[i] -= amounts[i] + debits[i]
                        v["consideration"] = float(amounts[i])
                        v["rounding"] = float(amounts[i] - delta * price)
                        fees[i] += debits[i]
                        v["fee"] = float(debits[i])
                    trades.append(
                        dict(
                            symbol=symbol,
                            requested=needs,
                            net=net,
                            filled=filled,
                            price=float(price),
                            fee=float(fee),
                            reason=reason,
                            allocation=splits,
                        )
                    )
            marks.update({s: decimal(r["close"]) for s, r in items.items()})
            held = {r["symbol"]: r["qty"] for r in db.execute("SELECT * FROM positions")}
            for s in set(held).union(*positions):
                if held.get(s, 0) != sum(p.get(s, 0) for p in positions):
                    raise ValueError("inventory mismatch")
            if sum(cash) != ledger.cash(aid, "USD"):
                raise ValueError("cash mismatch")
            slices = []
            signals = []
            account_nav = Decimal(0)
            for i, s in enumerate(d.rules):
                gaps = {}
                if rules[i]["cadence"] == "daily" or next(iter(items.values()))["month_end"]:
                    targets[i], gaps = select(items, s, rules[i], targets[i], settings.get("missing", "hold"), members)
                signals.append(targets[i].copy())
                if (_scenario is not None and _scenario["kind"] == "manual" and day >= _scenario["day"]):
                    targets[i][_scenario["symbol"]] = _scenario["weights"][i]
                    if sum(targets[i].values()) > 1 + 1e-9:
                        raise ValueError("manual target exceeds a sleeve's funded budget")
                nav = (
                    cash[i]
                    + sum(q * marks[k] for k, q in positions[i].items())
                    + sum(v for _, j, v in accruals if j == i)
                )
                if exit_plan:
                    next_day = str(next_session("us", current.day + timedelta(days=1)).day)
                    quantity = exit_plan["quantity"] if exit_plan["entry_day"] <= next_day < exit_plan["actual_exit_on"] else 0
                    weight = float(quantity * marks[exit_plan["symbol"]] / nav) if quantity else 0.0
                    if weight > 1:
                        raise ValueError("The fixed-share plan exceeds its unlevered funded budget.")
                    targets[i] = {exit_plan["symbol"]: weight} if weight else {}
                account_nav += nav
                slices.append(
                    dict(
                        revision=s.revision,
                        blocked=blocked[i],
                        target=targets[i].copy(),
                        holdings=positions[i].copy(),
                        cash=float(cash[i]),
                        nav=float(nav),
                        pnl=float(nav - capital[i]),
                        fees=float(fees[i]),
                        dividend=float(paid[i]),
                        gaps=gaps,
                        paused=day in pauses[i],
                    )
                )
            out = dict(
                day=day,
                inputs=signature,
                protectedCash=float(protected + pending),
                conversions=[c.model_dump(mode="json") for c in changes],
                signal=reference[day]["out"]["signal"] if reference is not None else signals,
                target=[v["target"] for v in slices],
                sleeves=slices,
                holdings=held,
                flow=float(flow),
                cash=float(sum(cash)),
                nav=float(account_nav),
                fee=float(sum(fees)),
                fills=trades,
                unsettled=float(sum(v for _, v in releases)),
                gaps=sorted(set(held) - set(items)),
            )
            output.append(out)
            ledger.event(
                aid,
                current.closes,
                "basket",
                "checkpoint",
                dict(
                    day=day,
                    inputs=signature,
                    out=out,
                    cash=cash,
                    capital=capital,
                    positions=positions,
                    targets=targets,
                    marks=marks,
                    accruals=accruals,
                    releases=releases,
                ),
            )
            prev = current
        first_diff = None
        if d.compare:
            test = json.loads(_ref(store, idea, d.compare, SCHEMA).content)["result"]
            if test["version"] != version or test["scope"] != "historical_replay":
                raise ValueError("choose a matching historical run with identical parameters; a changed pause or rule is a new scenario: omit compare and previous, and keep its results separate")
            from .divergence import differences

            left = {v["day"]: v for v in test["rows"]}
            right = {v["day"]: v for v in output}
            common = sorted(left.keys() & right.keys())
            if not common:
                raise ValueError("no shared window")
            first_diff = differences(left, right, common[0], common[-1], version)["first"]
        last = output[-1]["sleeves"]
        proposals = {}
        for i, sleeve in enumerate(last):
            for symbol, weight in sleeve["target"].items():
                held_value = float(marks[symbol]) * sleeve["holdings"].get(symbol, 0)
                if symbol in sleeve["gaps"] or "pause" in sleeve["gaps"].values():
                    proposals[symbol] = None
                elif proposals.get(symbol, 0) is not None:
                    proposed = weight * sleeve["nav"]
                    proposals[symbol] = (
                        proposals.get(symbol, 0)
                        + (min(proposed, held_value) if sleeve["paused"] else proposed) / output[-1]["nav"]
                    )
        return dict(
            proposals=proposals,
            key=key,
            account=aid,
            version=version,
            definition=definition,
            panel=d.panel,
            through=str(d.through),
            scope=mode,
            first=first_diff,
            members=sorted(output[-1]["holdings"]),
            sources=settings.get("revisions", []),
            count=len(output),
            rows=output[-30:],
            **({"scenario": _scenario, "scenario_version": digest(_scenario)} if _scenario is not None else {}),
            **({"exit_plan": exit_proof} if exit_proof else {}),
        )
