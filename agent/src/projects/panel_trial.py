"""A compiled, editable selection rule shared by native historical and Paper execution."""

import json
import re
from typing import Literal
from pydantic import Field
from .panel import resolve, BAR_FIELDS, FIELDS, PANEL, ordered_fields, field_checksum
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

    if schema != TRIAL:
        raise ValueError("Only single-symbol historical trials are supported")
    result = historical(store, idea, data, roots)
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
