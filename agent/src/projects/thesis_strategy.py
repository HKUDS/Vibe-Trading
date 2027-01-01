"""Turn a pinned valuation into a daily cash strategy and review actual execution evidence."""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
import math
from typing import Literal
from uuid import uuid4

from pydantic import Field

from .store import _check_note_secrets, canonical_json, now_iso
from .thesis_case import CASE, REVIEW, Text, _Model, _ref

TEST = "thesis-strategy/v1"
RECHECK = "strategy-feedback/v1"
_PROOF = object()
WARMUP = 5


class Trial(_Model):
    """Prices and returns are never supplied by the caller."""

    case_ref: Text | None = None
    scenario: Text | None = None
    symbol: Text | None = None
    claim: Text | None = Field(default=None, max_length=2000)
    risk: Text | None = Field(default=None, max_length=2000)
    source: Text | None = Field(default=None, max_length=1000)
    available: Text | None = None
    eps: float | None = Field(default=None, gt=0, le=1e7)
    multiple: float | None = Field(default=None, gt=0, le=1000)
    start: Text
    end: Text
    cash: int = Field(gt=0, le=1000000000)
    entry: float = Field(ge=0, lt=100)
    full: float = Field(gt=0, lt=100)
    cap: float = Field(gt=0, le=100)
    review_loss: float = Field(gt=0, le=100)
    lot_size: int | None = Field(default=None, gt=0, le=1000000)
    prior_feedback: Text | None = None


class Feedback(_Model):
    test: Text
    decision: Literal["keep", "revise", "pause"]
    updated_claim: Text = Field(max_length=2000)
    reason: Text = Field(max_length=2000)


def valuation(store, idea, rule):
    """Resolve the original investor claim, contrary evidence and per-share value."""
    from src.paper.prices import normalize, InstrumentError

    if rule.case_ref:
        if any(
            x is not None
            for x in (rule.eps, rule.multiple, rule.claim, rule.risk, rule.source, rule.available, rule.symbol)
        ):
            raise ValueError("mixed_valuation")
        rev = store.get_revision(rule.case_ref)
        if not rev or rev.schema not in (CASE, REVIEW):
            raise ValueError("missing_valuation")
        doc = json.loads(_ref(store, idea, rule.case_ref, rev.schema).content)
        case = doc["input"]
        at = datetime.fromisoformat(case["as_of"]).astimezone(UTC).date()
        if rev.schema == REVIEW:
            case = json.loads(_ref(store, idea, case["case_ref"], CASE).content)["input"]
        calc = doc["valuation"]
        rows = [r for r in calc["scenarios"] if r["id"] == rule.scenario]
        if len(rows) != 1 or calc.get("gaps"):
            raise ValueError("missing_valuation")
        symbol, currency, price = case["instrument"], case["currency"], rows[0]["per_share"]
        claim, risk = case["claim"], case["alternative"]
    else:
        if rule.scenario or not all(
            (rule.symbol, rule.eps, rule.multiple, rule.claim, rule.risk, rule.source, rule.available)
        ):
            raise ValueError("missing_valuation")
        symbol, claim, risk = rule.symbol, rule.claim, rule.risk
        at, price = date.fromisoformat(rule.available), rule.eps * rule.multiple
        currency = None

    def canonical(ticker):
        try:
            return normalize(ticker)
        except InstrumentError:
            return None, None

    code, market = canonical(symbol)
    base = {"us": "USD", "hk": "HKD", "cn_a": "CNY"}.get(market)
    if (
        not base
        or currency
        and currency != base
        or idea.instruments
        and code not in {canonical(x)[0] for x in idea.instruments}
    ):
        raise ValueError("check_instrument_currency")
    if market == "hk" and not rule.lot_size:
        raise ValueError("missing_lot_size")
    if not math.isfinite(price) or price <= 0 or rule.entry >= rule.full:
        raise ValueError("check_thresholds")
    if rule.prior_feedback:
        prev = json.loads(_ref(store, idea, rule.prior_feedback, RECHECK).content)
        if prev["result"]["symbol"] != code:
            raise ValueError("check_instrument_currency")
        if rule.case_ref:
            claim = prev["input"]["updated_claim"]
    return dict(
        symbol=code, market=market, currency=base, price=price, available=at.isoformat(), claim=claim, risk=risk
    )


def signal_source(rule, price):
    """Compile validated numbers only. The daily engine shifts close signals to the next open."""
    return f"""class SignalEngine:
    def generate(self, history):
        targets = {{}}
        for symbol, frame in history.items():
            discount = (1 - frame.close / {price!r}) * 100
            scale = (discount - {rule.entry!r}) / {rule.full - rule.entry!r}
            targets[symbol] = scale.clip(0, 1) * {rule.cap / 100!r}
        return targets
"""


def _bars(rule, value):
    from src.market_data import fetch_market_data
    from src.paper.calendar import session, READY_DELAY
    import pandas as pd

    start, end = date.fromisoformat(rule.start), date.fromisoformat(rule.end)
    if start <= date.fromisoformat(value["available"]) or start >= end or (end - start).days > 730:
        raise ValueError("check_test_dates")
    now = datetime.now(UTC)
    if end > now.date():
        raise ValueError("check_test_dates")
    symbol = value["symbol"]
    days = []
    for offset in range((end - start).days + 1):
        current = session(value["market"], start + timedelta(days=offset))
        if current:
            if not current.scheduled or current.closes + READY_DELAY > now:
                raise ValueError("incomplete_session")
            days.append(current.day.isoformat())
    if len(days) < WARMUP + 10:
        raise ValueError("short_history")
    result = fetch_market_data(
        codes=[symbol],
        start_date=days[0],
        end_date=days[-1],
        source="auto",
        interval="1D",
        max_rows=1000,
        adjustment="raw",
        include_provenance=True,
    )
    meta = result.get("_provenance", {}).get(symbol, {})
    rows = result.get(symbol)
    if (
        not isinstance(rows, list)
        or not meta.get("source")
        or meta.get("adjustment") != "raw"
        or meta.get("quote_currency") != value["currency"]
        or meta.get("currency_conversion", "none") != "none"
        or [r["trade_date"][:10] for r in rows] != days
    ):
        raise ValueError("missing_raw_bars")
    frame = pd.DataFrame(rows, index=pd.DatetimeIndex(days, name="trade_date"))
    fields = ["open", "high", "low", "close", "volume"]
    if not set(fields) <= set(frame.columns):
        raise ValueError("missing_raw_bars")
    frame = frame[fields].astype(float)
    if not all(math.isfinite(x) and x > 0 for x in frame.values.flat):
        raise ValueError("missing_raw_bars")
    return frame, meta["source"]


def _run(store, roots, strategy, rule, value, frame, provider, *, research_panel=None, program=None, slippage_bps=None):
    from src.config.paths import get_runs_dir
    from src.tools.backtest_tool import run_backtest, _bench_inputs, _bench_report
    from .store import idea_definition_sha256
    from .runrefs import to_ref
    from src.tools.path_utils import safe_run_dir
    from .strategy_stages import _card, _metrics

    symbol = value["symbol"]
    root = get_runs_dir() / ("valuation_" + uuid4().hex)
    root = safe_run_dir(str(root), roots=roots)
    root.mkdir(parents=True)
    snap = root / "snapshot"
    snap.mkdir()
    csv_file = snap / "prices.csv"
    frame.to_csv(csv_file)
    manifest = snap / "manifest.json"
    item = dict(
        path=csv_file.name,
        sha256=sha256(csv_file.read_bytes()).hexdigest(),
        attrs=dict(adjustment="raw", quote_currency=value["currency"], source=provider),
    )
    manifest.write_text(json.dumps(dict(schema_version=1, interval="1D", frames={symbol: item}, sources=[provider])))
    config = dict(
        idea_id=strategy.idea_id,
        codes=[symbol],
        source="local",
        start_date=frame.index[0].date().isoformat(),
        end_date=frame.index[-1].date().isoformat(),
        interval="1D",
        engine="daily",
        initial_cash=rule.cash,
        position_adjustment="rebalance",
        cash_execution=dict(rebalance="daily", adv_window=WARMUP, max_participation=0.01),
        warmup_bars=WARMUP,
        frozen_data_manifest=str(manifest),
    )
    if slippage_bps is not None:
        config["cash_execution"]["slippage_bps"] = slippage_bps
    if research_panel:
        config["research_panel"] = research_panel
    if value["market"] == "hk":
        config["hk_lot_sizes"] = {symbol: rule.lot_size}
    (root / "config.json").write_text(json.dumps(config))
    (root / "code").mkdir()
    (root / "code/signal_engine.py").write_text(program or signal_source(rule, value["price"]))
    inputs = _bench_inputs(root)
    launch = idea_definition_sha256(strategy)
    result = json.loads(run_backtest(str(root), roots=roots))
    bench = result.get("bench_record", {})
    if result["status"] != "ok":
        raise ValueError("trial_failed")
    pin = _bench_report(root, config, inputs, (root / "artifacts/metrics.csv").read_bytes())
    if bench.get("status") != "recorded":
        # Keep a report for an identical rerun or a period without closed
        # trades. Neither is a new observation for the decay monitor.
        if bench.get("status") != "skipped" or bench.get("reason") not in (
            "backtest produced no trades", "identical bench already recorded"
        ):
            raise ValueError("trial_failed")
        ref = to_ref(str(root))
        evidence = dict(launch_sha256=launch, report_sha256=pin)
        with store._project_lock(strategy.project_id):
            current = store.get_idea(strategy.idea_id)
            if current is None or idea_definition_sha256(current) != launch:
                raise ValueError("invalid_evidence")
            store.run_launch(strategy, ref, save=evidence)
            store.add_edge(
                strategy.project_id,
                kind="run",
                src=strategy.idea_id,
                dst=ref.to_dict(),
                attrs=evidence,
                source=strategy.source,
            )
    card, files, _, version = _card(root, pin)
    metrics = _metrics(root, card, files)
    fills = [json.loads(line) for line in (root / "artifacts/execution.jsonl").read_text().splitlines() if line.strip()]
    with (root / "artifacts/target_positions.csv").open() as stream:
        targets = list(csv.DictReader(stream))
    if not targets or targets[0]["timestamp"][:10] != frame.index[WARMUP].date().isoformat():
        raise ValueError("check_test_dates")
    executed = [
        dict(day=r["day"], side=r["side"], qty=r["filled"], price=float(r["price"])) for r in fills if r["filled"]
    ]
    return dict(
        run=root.name,
        report=pin,
        version=version,
        **metrics,
        fills=len(executed),
        examples=executed if len(executed) <= 5 else [executed[0], *executed[-4:]],
        fixed_slippage=(sum(float(r["fixed_slippage"]) for r in fills if r["filled"])
                        if all(r.get("fixed_slippage") is not None for r in fills if r["filled"]) else None),
        first_target=float(targets[0][symbol]),
    )


def backtest(store, idea, rule, source, roots):
    """Replay disjoint windows with the same native daily Paper execution policy."""
    value = valuation(store, idea, rule)
    frame, provider = _bars(rule, value)
    symbol = value["symbol"]
    titles = {row.title for row in store.list_ideas(universe=symbol)}
    name = f"{symbol} · {value['price']:g} {value['currency']} · {rule.entry:g}% → {rule.full:g}% · ≤ {rule.cap:g}%"
    title = name
    sequence = 1
    while title in titles:
        sequence += 1
        title = f"{name} · #{sequence}"
    strategy = store.create_idea(
        idea.project_id,
        kind="strategy",
        title=title,
        source=source,
        universe=symbol,
        instruments=[symbol],
        thesis=value["claim"],
        derived_from=idea.idea_id,
        invalidation_notes=value["risk"],
        signal_definition=f"100 × (1 − close / {value['price']})",
        entry_rules=f"> {rule.entry:g}%",
        exit_rules=f"≤ {rule.entry:g}%",
        position_sizing=f"0 → {rule.cap:g}% @ {rule.full:g}%",
    )
    split = len(frame) - max(5, (len(frame) - WARMUP) // 5)
    try:
        initial = _run(store, roots, strategy, rule, value, frame.iloc[:split], provider)
        replay = _run(store, roots, strategy, rule, value, frame.iloc[split - WARMUP :], provider)
        if initial["version"] != replay["version"] or initial["end"] >= replay["start"]:
            raise ValueError("invalid_evidence")
    except Exception:
        store.set_lifecycle(strategy.idea_id, "disabled", reason="Incomplete valuation test", source=source)
        raise
    close = float(frame.close.iloc[-1])
    margin = (1 - close / value["price"]) * 100
    target = rule.cap * min(1.0, max(0.0, (margin - rule.entry) / (rule.full - rule.entry)))
    return dict(
        **value,
        strategy=strategy.idea_id,
        provider=provider,
        close=close,
        margin=round(margin, 6),
        weight=round(target, 6),
        backtest=initial,
        replay=replay,
    )


def check_result(store, idea, document):
    """Reopen pinned reports and read only eligible Paper results from their own account."""
    from .strategy_stages import stages

    result = document["result"]
    strategy = store.get_idea(result["strategy"])
    if not strategy or strategy.project_id != idea.project_id or strategy.derived_from != idea.idea_id:
        raise ValueError("invalid_evidence")
    rows = stages(store, strategy)["stages"]
    for name in ("backtest", "replay"):
        pin = result[name]
        if not any(
            row["stage"] == "backtest"
            and row["run"] == pin["run"]
            and not row["reason"]
            and row.get("report") == pin["report"]
            and row.get("version") == pin["version"]
            and row.get("total_return") == pin["total_return"]
            for row in rows
        ):
            raise ValueError("invalid_evidence")
    accounts = []
    for row in rows:
        if row["stage"] != "shadow" or row["run"] != result["replay"]["run"] or not row.get("account"):
            continue
        accounts.append(
            {
                k: row.get(k)
                for k in (
                    "account",
                    "binding",
                    "paper_version",
                    "start",
                    "end",
                    "total_return",
                    "drawdown",
                    "trades",
                    "reason",
                )
            }
        )
    threshold = document["input"]["review_loss"]
    observed = [result["backtest"], result["replay"], *(a for a in accounts if not a["reason"])]
    flags = []
    if not result["replay"]["fills"]:
        flags.append("no_fills")
    if any(abs(row["drawdown"]) * 100 >= threshold for row in observed):
        flags.append("drawdown")
    if result["backtest"]["total_return"] > 0 and result["replay"]["total_return"] < 0:
        flags.append("reversed")
    if any(a["total_return"] < 0 for a in accounts if not a["reason"]):
        flags.append("paper_loss")
    periods = {
        name: {key: result[name][key] for key in ("start", "end", "total_return", "drawdown", "fills", "report")}
        for name in ("backtest", "replay")
    }
    return dict(symbol=result["symbol"], flags=flags, accounts=accounts, periods=periods, review_loss=threshold)


def execute(store, idea, schema, payload, source, roots):
    """Save host-generated evidence or an explicit investor decision, never supplied performance."""
    if idea.kind != "hypothesis" or not isinstance(payload, dict) or idea.disabled_at:
        raise ValueError("select_active_hypothesis")
    _check_note_secrets(canonical_json(payload), [])
    if schema == TEST:
        model = Trial.model_validate(payload)
        result = backtest(store, idea, model, source, roots)
    elif schema == RECHECK:
        model = Feedback.model_validate(payload)
        original = json.loads(_ref(store, idea, model.test, TEST).content)
        result = check_result(store, idea, original)
    else:
        raise ValueError("invalid research schema")
    document = dict(input=model.model_dump(exclude_none=True), result=result)
    rev, created = store.save_note(
        project_id=idea.project_id,
        idea_id=idea.idea_id,
        source=source,
        schema=schema,
        subject=schema + " · " + result["symbol"],
        data_as_of=now_iso(),
        content=canonical_json(document),
        _strategy_proof=_PROOF,
    )
    return dict(revision=rev.revision_id, created=created, document=document)
