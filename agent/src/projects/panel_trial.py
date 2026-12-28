"""A compiled, editable selection rule shared by native historical and Paper execution."""

import json
import re
from datetime import date, datetime, UTC
from typing import Literal
from pydantic import Field
from .panel import resolve, read, BAR_FIELDS, FIELDS, PANEL, _extension, ordered_fields, field_checksum
from .thesis_case import Text, _Model, _ref
from .trained import digest
from .updates import Test, passed
from .store import canonical_json, idea_definition_sha256

BATCH = "panel-batch/v1"
RULE = "panel-rule/v1"
TRIAL = "panel-trial/v1"
PAPER = "panel-paper/v1"
_OWNER = object()


class Rule(_Model):
    panel: Text
    text: Text
    tests: list[Test] = Field(default_factory=list, max_length=8)
    cadence: Literal["daily", "monthly"] = "daily"
    weight: float = Field(gt=0, le=1)
    previous: str = ""


def compile_rule(store, idea, data):
    d = Rule.model_validate(data)
    if idea.kind != "strategy":
        raise ValueError(
            "For a dated roster only, keep the current idea and use theme/v1 with panel, "
            "source, tests and cutoffs. No new strategy is needed. For a trading rule "
            "choose a strategy in the panel project."
        )
    report, rows = resolve(store, idea, d.panel)
    if not d.tests:
        pattern = r"(surprise|fundamental|estimate|event|member|close|volume|超预期|基本面|预期|事件|成员|收盘价|成交量)\s*(>=|<=|>|<|=)\s*(-?\d+(?:\.\d+)?)"
        aliases = {"超预期": "surprise", "基本面": "fundamental", "预期": "estimate", "事件": "event",
                   "收盘价": "close", "成交量": "volume", "成员": "member"}
        for k, op, n in re.findall(pattern, d.text.lower()):
            d.tests.append(
                Test(
                    metric=aliases.get(k, k),
                    op={">": "gt", ">=": "ge", "<": "lt", "<=": "le", "=": "eq"}[op],
                    value=float(n),
                )
            )
        if "月末" in d.text or "month" in d.text.lower():
            d.cadence = "monthly"
        rest = re.sub(pattern, "", d.text.lower())
        if re.sub(
            r"\b(?:and|if|then|monthly|month.end|members|cash|else|daily)\b|月末|选成分股|满足|才入选|否则持有现金|且|每日|[ ，,。&]",
            "",
            rest,
        ).strip():
            raise ValueError("unparsed rule text: enter explicit tests, e.g. [{metric:member,op:eq,value:1}] "
                             "for members. Set cadence and total weight on the rule. For ranking supply "
                             "top_n and rank_by on the subsequent basket-replay sleeve.")
        if not d.tests or len(d.tests) > 8 or re.search("or\\b|或者|或", d.text.lower()):
            raise ValueError("choose editable AND conditions or retain code mode")
    if any(t.metric not in (*FIELDS, *BAR_FIELDS, *report["input"].get("metrics", {})) for t in d.tests):
        raise ValueError("choose a frozen field")
    prior = None
    if d.previous:
        prior = json.loads(_ref(store, idea, d.previous, RULE).content)["result"]["rule"]
    rule = d.model_dump(exclude={"panel", "previous"})
    if prior and any(t["metric"] not in rows[0] for t in prior["tests"]):
        raise ValueError("prior metric missing")
    explanation = []
    weights = {}
    prior_weights = {}
    signals = {}
    for r in rows:
        checks = [dict(**t.model_dump(), actual=r[t.metric], matched=passed(t, r[t.metric])) for t in d.tests]
        target = d.weight if r["member"] and all(v["matched"] for v in checks) else 0.0
        previous = (
            None
            if not prior
            else prior["weight"]
            if r["member"] and all(passed(Test.model_validate(t), r[t["metric"]]) for t in prior["tests"])
            else 0.0
        )
        symbol = r["symbol"]
        actual = weights.get(symbol, 0.0)
        old = prior_weights.get(symbol, 0.0) if prior else None
        if d.cadence == "daily" or r["month_end"]:
            weights[symbol] = target
        if prior and (prior["cadence"] == "daily" or r["month_end"]):
            prior_weights[symbol] = previous
        explanation.append(
            dict(
                day=r["day"],
                symbol=symbol,
                checks=checks,
                signal_day=signals.get(symbol),
                matched=target,
                signal=weights.get(symbol, 0.0),
                target=actual,
                previous=old,
                changed=old is not None and actual != old,
            )
        )
        if d.cadence == "daily" or r["month_end"]:
            signals[symbol] = r["day"]
    # Retain the first signal and its next-session execution even on long panels.
    transitions = [i for i, row in enumerate(explanation)
                   if row["target"] != row["signal"] or row["changed"]]
    samples = {i for i in transitions[:10]}
    changes = {(explanation[k]["symbol"], explanation[k]["day"]) for k in samples}
    for i, row in enumerate(explanation):
        pin = (row["symbol"], row["signal_day"])
        if pin in changes:
            samples.add(i)
            changes.remove(pin)
    return dict(
        version=digest(rule),
        definition=idea_definition_sha256(idea),
        panel=d.panel,
        rule=rule,
        count=len(rows),
        changes=sum(r["changed"] for r in explanation),
        earlier=[explanation[i] for i in sorted(samples) if i < len(explanation) - 60],
        rows=explanation[-60:],
    )


def _fields(rule):
    return ordered_fields(Test.model_validate(t).metric for t in rule["tests"])


def program(rule):
    fields = _fields(rule)
    ops = {"gt": ">", "ge": ">=", "lt": "<", "le": "<=", "eq": "=="}
    tests = ["(frame.research_member == 1)"]
    for t in rule["tests"]:
        test = Test.model_validate(t)
        if test.metric not in fields:
            raise ValueError("invalid field")
        tests.append(f"(frame.research_{test.metric} {ops[test.op]} {test.value!r})")
    expr = " & ".join(tests)
    if rule["cadence"] == "monthly":
        expr = f"({expr}).where(frame.research_month_end == 1).ffill().fillna(False)"
    return f"""class SignalEngine:
    def generate(self, history):
        targets = {{}}
        for symbol, frame in history.items():
            targets[symbol] = ({expr}).astype(float) * {float(rule["weight"])!r}
        return targets
"""


class Trial(_Model):
    revision: Text
    symbol: Text
    cash: float = Field(gt=0)
    start: str = ""
    end: str = ""
    slippage_bps: float = Field(default=5, ge=0, lt=10000, strict=True,
                                description="One-way adverse slippage in bp. Uses native US Paper fees separately.")


class Continue(_Model):
    trial: Text
    through: Text
    panel: str = ""
    previous: str = ""
    probe_panel: str = ""
    mode: Literal["replay", "bind", "advance"] = "replay"


def dataset(store, idea, revision, symbol):
    import pandas as pd
    from src.paper.prices import normalize

    d, rows = resolve(store, idea, revision)
    from .panel import execution_compatible
    execution_compatible(d, {symbol})
    if d["input"]["membership"] != "historical":
        raise ValueError("historical_membership_required")
    if normalize(symbol)[1] != "us":
        raise ValueError("us_daily_required")
    if idea.instruments and symbol not in idea.instruments:
        raise ValueError("outside_strategy_universe")
    series = [r for r in rows if r["symbol"] == symbol]
    if not series or any(r["member"] is None or r.get("exit_return") is not None for r in series):
        raise ValueError("check session membership and exit treatment")
    frame = pd.DataFrame(
        [{k: r[k] for k in ("open", "high", "low", "close", "volume")} for r in series],
        index=pd.to_datetime([r["day"] for r in series]),
    )
    frame.index.name = "date"
    frame.attrs["adjustment"] = "raw"
    return d, series, frame


def materialize(series, symbol, fields=FIELDS):
    return {symbol: {r["day"]: [r[k] for k in fields] for r in series}}


def historical(store, idea, data, roots):
    from .thesis_strategy import _run, WARMUP
    from src.paper.calendar import PROBES

    d = Trial.model_validate(data)
    prior = json.loads(_ref(store, idea, d.revision, RULE).content)["result"]
    if prior["definition"] != idea_definition_sha256(idea):
        raise ValueError("review current definition")
    doc, series, frame = dataset(store, idea, prior["panel"], d.symbol)
    frame = frame.loc[d.start or None : d.end or None]
    if len(frame) < WARMUP + 3:
        raise ValueError("include five warmup sessions")
    rows = [r for r in series if frame.index[0].date().isoformat() <= r["day"] <= frame.index[-1].date().isoformat()]
    fields = _fields(prior["rule"])
    values = materialize(rows, d.symbol, fields)
    meta = dict(
        schema=PANEL,
        revision=prior["panel"],
        version=doc["result"]["version"],
        fields=fields,
        checksum=field_checksum(fields, values),
        values=values,
    )
    result = _run(
        store,
        roots,
        idea,
        d,
        dict(symbol=d.symbol, market="us", currency="USD"),
        frame,
        "local",
        research_panel=meta,
        program=program(prior["rule"]),
        slippage_bps=d.slippage_bps,
    )
    return dict(
        **result,
        panel=prior["panel"],
        rule=d.revision,
        symbol=d.symbol,
        definition=prior["definition"],
        probe_required=PROBES["us"] not in doc["result"]["symbols"],
        slippage_bps=d.slippage_bps,
        first_execution_day=rows[WARMUP]["day"],
        warmup=rows[WARMUP - 1]["day"],
        last=rows[-1]["day"],
    )


def execute(store, idea, schema, data, source, roots):
    from .store import now_iso

    if schema == "basket-replay/v1":
        from .basket import replay

        result = replay(store, idea, data)
    elif schema == BATCH:
        result = batch(store, idea, data, roots)
    elif schema == TRIAL:
        result = historical(store, idea, data, roots)
    else:
        if source != "user":
            raise ValueError("owner must choose a Paper replay")
        result = advance(store, idea, data)
    rev, created = store.save_note(
        project_id=idea.project_id,
        idea_id=idea.idea_id,
        subject=schema + " · " + idea.idea_id,
        source=source,
        schema=schema,
        content=canonical_json(dict(input=data, result=result)),
        data_as_of=now_iso(),
        _panel_proof=_OWNER,
    )
    return dict(revision=rev.revision_id, created=created, document=json.loads(rev.content))


def advance(store, idea, data):
    """Advance a dedicated local ledger only, never a broker or an existing user account."""
    from .strategy_stages import _card, local_run
    from src.paper.calendar import session, READY_DELAY, PROBES
    from src.paper.binding import prepare
    from src.paper.prices import Prices, Instrument
    from src.paper.ledger import Ledger
    from src.paper.settle import settle
    from .divergence import differences
    import csv
    import pandas as pd

    d = Continue.model_validate(data)
    test = json.loads(_ref(store, idea, d.trial, TRIAL).content)["result"]
    if test["definition"] != idea_definition_sha256(idea):
        raise ValueError("review changed strategy")
    root = local_run(test["run"])
    _, files, config, version = _card(root, test["report"])
    symbol = test["symbol"]
    ref = d.panel or test["panel"]
    panel, series, frame = dataset(store, idea, ref, symbol)
    prior = None
    if d.previous:
        prior = json.loads(_ref(store, idea, d.previous, PAPER).content)["result"]
        if prior["trial"] != d.trial or prior["through"] > d.through:
            raise ValueError("select same trial and later date")
    origin = prior["panel"] if prior else test["panel"]
    if ref != origin:
        if panel["input"]["previous"] != origin:
            raise ValueError("extend the selected input revision")
        _, before, _ = dataset(store, idea, origin, symbol)
        if series[: len(before)] != before:
            raise ValueError("changed_history_replay_separately")
    through = date.fromisoformat(d.through)
    end = session("us", through)
    if not end or str(through) > series[-1]["day"] or d.through < test["warmup"]:
        raise ValueError("select a covered trading day")
    clock = datetime.now(UTC)
    finish = end.closes + READY_DELAY
    if finish > clock:
        raise ValueError("future session")
    replay = d.mode == "replay"
    if (
        prior
        and (prior["scope"] == "historical_replay") != replay
        or not prior
        and d.mode == "advance"
        or prior
        and d.mode == "bind"
    ):
        raise ValueError("keep forward accounts separate")
    since = (
        prior["since"]
        if prior
        else (session("us", date.fromisoformat(test["warmup"])).closes + READY_DELAY if replay else clock).isoformat()
    )
    if d.mode == "bind":
        from src.paper.prices import last_completed_day

        if through != last_completed_day("us", clock) or not panel["input"]["clock"] == "received":
            raise ValueError("bind after collecting the latest close and received records")
        finish = clock
    # A historical market calendar must never add a security or features to the strategy.
    probe = PROBES["us"]
    extra = d.probe_panel or (prior or {}).get("probe_panel", "")
    if prior and extra != prior.get("probe_panel", ""):
        raise ValueError("continue with the original market probe")
    _, all_rows = resolve(store, idea, ref)
    if extra:
        if not replay or any(r["symbol"] == probe for r in all_rows):
            raise ValueError("a separate probe is only for historical replays without SPY.US")
        _, supplement = resolve(store, idea, extra)
        all_rows = all_rows + [r for r in supplement if r["symbol"] == probe]
    probe_days = {r["day"] for r in all_rows if r["symbol"] == probe}
    if not probe_days:
        raise ValueError("include SPY.US raw market probe bars")
    if extra and any(test["warmup"] <= r["day"] <= d.through and r["day"] not in probe_days for r in series):
        raise ValueError("select SPY.US coverage through the replay date")
    key = digest([idea.idea_id, d.trial, since] + ([extra] if extra else []))
    folder = store.project_dir(idea.project_id) / "simulation"
    if folder.is_symlink():
        raise ValueError("invalid ledger path")
    folder.mkdir(exist_ok=True)
    path = folder / (key + ".db")
    if path.is_symlink():
        raise ValueError("invalid ledger path")
    def fetch(**params):
        result = {"_provenance": {}}
        for code in params["codes"]:
            marks = [
                dict(date=v["day"], **{k: v[k] for k in ("open", "high", "low", "close", "volume")})
                for v in all_rows
                if v["symbol"] == code and params["start_date"] <= v["day"] <= params["end_date"]
            ]
            if marks:
                result[code] = pd.DataFrame(marks)
                result[code].attrs["adjustment"] = "raw"
                result["_provenance"][code] = dict(source="local", quote_currency="USD")
        return result

    bound = materialize(series, symbol, config["research_panel"]["fields"])
    token = _extension.set((config["research_panel"]["version"], bound))
    try:
        with Ledger.open(path) as ledger:
            prices = Prices(ledger, fetch)
            db = ledger.connection
            account = db.execute("SELECT id FROM accounts").fetchone()
            if not account:
                opening = prepare(
                    prices,
                    test["run"],
                    datetime.fromisoformat(since),
                    report_sha256=test["report"],
                    metadata=lambda name, market, deadline: Instrument(name, market, "USD", None, False),
                )
                aid = ledger.create(
                    "Panel simulation",
                    "USD",
                    config["initial_cash"],
                    datetime.fromisoformat(since),
                    request_id=key,
                    opening=opening,
                    automatic=False,
                )
            else:
                aid = account[0]
            if prior and aid != prior["account"]:
                raise ValueError("missing prior ledger")
            state = settle(ledger, prices, aid, finish)
            decision = {
                r["session_date"]: json.loads(r["targets"])["weights"]
                for r in db.execute("SELECT * FROM strategy_targets")
            }
            fills = {}
            for v in db.execute("SELECT f.*,o.side FROM fills f JOIN orders o ON f.order_id=o.id"):
                fills.setdefault(v["session_date"], []).append(
                    dict(side=v["side"], quantity=v["qty"], price=float(v["price"]), fee=float(v["fee"]))
                )
            actual = {}
            for row in db.execute("SELECT * FROM nav WHERE date<=? ORDER BY date", (d.through,)):
                day = row["date"]
                actual[day] = dict(
                    target=decision.get(day),
                    cash=float(row["cash_base"]),
                    nav=float(row["nav_base"]),
                    fills=fills.get(day, []),
                    hindsight=bool(row["hindsight"]),
                )
    finally:
        _extension.reset(token)

    def csv_rows(name):
        if "artifacts/" + name not in files:
            raise ValueError("unsealed daily evidence")
        with (root / "artifacts" / name).open() as f:
            return list(csv.DictReader(f))

    expected = {
        v["date"]: dict(cash=float(v["cash_base"]), nav=float(v["nav_base"]), fills=[]) for v in csv_rows("account.csv")
    }
    for v in csv_rows("target_positions.csv"):
        expected[v["timestamp"][:10]]["target"] = {symbol: float(v[symbol])}
    for line in (root / "artifacts/execution.jsonl").read_text().splitlines():
        v = json.loads(line)
        if v["filled"]:
            expected[v["day"]]["fills"].append(
                dict(quantity=v["filled"], side=v["side"], price=float(v["price"]), fee=float(v.get("fee", 0)))
            )
    values = bound[symbol]
    for group, matrix in [(actual, values), (expected, config["research_panel"]["values"][symbol])]:
        for day, v in group.items():
            prev = max(k for k in matrix if k < day)
            v["inputs"] = digest(matrix[prev])
            v["fee"] = sum(f["fee"] for f in v["fills"])
            v["signal"] = v["target"]
    common = sorted(set(expected) & set(actual))
    diff = differences(expected, actual, common[0], common[-1], version) if common and replay else None
    return dict(
        trial=d.trial,
        probe_panel=extra,
        panel=ref,
        definition=test["definition"],
        version=version,
        account=aid,
        since=since,
        through=d.through,
        run=test["run"],
        report=test["report"],
        scope="historical_replay" if replay else "bound_local",
        status=state.status,
        reason=state.reason,
        members=[symbol]
        if sum(f["quantity"] * (1 if f["side"] == "buy" else -1) for k in actual for f in actual[k]["fills"]) > 0
        else [],
        rows=[dict(day=k, **v) for k, v in actual.items()][-60:],
        first=diff and diff["first"],
        compared=len(common),
        symbol=symbol,
    )


class Interval(_Model):
    start: Text
    end: Text


class Batch(_Model):
    revision: Text
    symbols: list[Text] = Field(min_length=1, max_length=5)
    periods: list[Interval] = Field(min_length=1, max_length=4)
    costs: list[float] = Field(min_length=1, max_length=5)
    cash: float = Field(gt=0)
    holdout_start: Text


def batch(store, idea, data, roots):
    """Repeat a locked strategy on disjoint validation windows via native Lab cost studies."""
    from src.research_lab.service import run

    d = Batch.model_validate(data)
    if (
        len(set(d.symbols)) != len(d.symbols)
        or len(set(d.costs)) != len(d.costs)
        or any(not 0 <= v <= 100 for v in d.costs)
    ):
        raise ValueError("duplicate symbol or invalid fee multiplier")
    if any(
        date.fromisoformat(p.start) >= date.fromisoformat(p.end)
        or date.fromisoformat(p.end) >= date.fromisoformat(d.holdout_start)
        for p in d.periods
    ) or any(x.end >= y.start for x, y in zip(d.periods, d.periods[1:])):
        raise ValueError("reserve the holdout and order validation windows. For one saved rule run panel-trial/v1 with revision, symbol, cash and optional start/end.")
    rows = []
    for symbol in d.symbols:
        for p in d.periods:
            params = dict(symbol=symbol, **p.model_dump(), cash=d.cash, revision=d.revision)
            try:
                trial = historical(store, idea, params, roots)
                state = run(
                    "cost_sensitivity",
                    dict(
                        run_dir=trial["run"],
                        source_card_sha256=trial["report"],
                        scenarios=[dict(name=str(v), fee_multiplier=v) for v in d.costs],
                    ),
                )
                if state["status"] != "completed":
                    raise ValueError(state.get("error", "study failed"))
                for item in state["result"]["rows"]:
                    rows.append(
                        dict(
                            **params,
                            run=trial["run"],
                            report=trial["report"],
                            study=state["id"],
                            study_report=state["report_sha256"],
                            fee_multiplier=item["fee_multiplier"],
                            total_return=item["total_return"],
                            drawdown=item.get("max_drawdown"),
                            status="measured" if item.get("execution", {}).get("filled") else "no_trades",
                        )
                    )
            except (ValueError, OSError, RuntimeError, KeyError) as exc:
                rows.extend(dict(**params, fee_multiplier=v, status="failed", reason=str(exc)[:500]) for v in d.costs)
    valid = [r for r in rows if r["status"] != "failed"]
    return dict(
        rows=rows,
        definition=idea_definition_sha256(idea),
        coverage=len(valid) / len(rows),
        worst=min(valid, key=lambda r: r["total_return"], default=None),
        failures=len(rows) - len(valid),
    )


def wrapup(store, idea, data):
    """Recompute a selected local allocation and retain the entire chain of evidence."""
    from src.portfolio.service import PortfolioService

    if set(data) - {"symbol"} != {"paper", "review", "decision"} or not str(data["decision"]).strip():
        raise ValueError("supply review and decision")
    if "symbol" in data:
        basket = json.loads(_ref(store, idea, data["paper"], "basket-replay/v1").content)
        paper = basket["result"]
        symbol = data["symbol"]
        weight = paper.get("proposals", {}).get(symbol)
        if weight is None:
            raise ValueError("select a supported basket target")
        paper = dict(paper, symbol=symbol, trial=None, rows=[dict(target={symbol: weight})])
        trial = dict(rule=[s["revision"] for s in basket["input"]["rules"]])
        rule = paper
    else:
        paper = json.loads(_ref(store, idea, data["paper"], PAPER).content)["result"]
        trial = json.loads(_ref(store, idea, paper["trial"], TRIAL).content)["result"]
        rule = json.loads(_ref(store, idea, trial["rule"], RULE).content)["result"]
    if rule["definition"] != idea_definition_sha256(idea):
        raise ValueError("review changed idea")
    panel = read(store, idea, paper["panel"], PANEL)
    review = data["review"]
    if (
        set(review) - {"paper_account", "paper_marks", "plan", "snapshot_id", "disclosures", "candidates", "tree", "joint", "flows", "budget"}
        or "plan" not in review
    ):
        raise ValueError("choose an allocation review")
    service = PortfolioService()
    result = service.review(review)
    if review.get("snapshot_id") != "sample":
        live = result if review.get("paper_account") else service.latest()
        if not live or live["snapshot_id"] != review.get("snapshot_id"):
            raise ValueError("refresh the current snapshot")
        for c in review.get("candidates", []):
            if not c.get("at") or (datetime.now(UTC) - datetime.fromisoformat(c["at"])).total_seconds() > 3600 * c.get(
                "max_age_hours", 24
            ):
                raise ValueError("refresh candidate prices")
    from src.portfolio.review_market import identity

    if identity(paper["symbol"]) not in review["plan"]["targets"] or result["as_of"][:10] < paper["through"]:
        raise ValueError("use the same symbol and a later book")
    return dict(
        paper=data["paper"],
        trial=paper["trial"],
        rule=trial["rule"],
        panel=paper["panel"],
        sources=panel["input"]["revisions"] if "revisions" in panel["input"] else [],
        version=paper["version"],
        scope=paper["scope"],
        as_of=result["as_of"],
        nav_usd=result["book"]["nav_usd"],
        current=next((v["weight"] for v in result["book"]["rows"] if v["id"] == identity(paper["symbol"])), 0.0),
        snapshot_id=result["snapshot_id"],
        symbol=paper["symbol"],
        original=(paper["rows"][-1].get("target") or {}).get(paper["symbol"]) if paper["rows"] else None,
        target=review["plan"]["targets"][identity(paper["symbol"])],
        decision=data["decision"],
        rows=result["allocation"].get("plans", []),
        alternative=result.get("alternative"),
        blocked=result["allocation"].get("blocked"),
    )
