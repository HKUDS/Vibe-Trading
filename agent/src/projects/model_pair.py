"""Compare frozen models using common, dated inputs and independent Paper books."""

from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Literal

from pydantic import Field

from .thesis_case import _Model, Text
from .thesis_review import instant
from .trained import Input, load, predict, digest


class Day(_Model):
    day: Text
    cutoff: Text
    values: list[float]
    open: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: int = Field(ge=0)
    outcomes: dict[str, Literal["abstain", "timeout", "violation", "late", "changed"]] = Field(default_factory=dict)


class Comparison(_Model):
    fee_per_unit: float = Field(default=0, ge=0)
    models: list[Text] = Field(min_length=2, max_length=2)
    symbol: Text
    features: list[Text]
    cash: float = Field(gt=0)
    budget: int = Field(gt=0, le=1000)
    tools: list[Text] = Field(max_length=0)
    source: Text
    days: list[Day] = Field(min_length=2, max_length=100)
    max_weight: float = Field(gt=0, le=1)


def _execution_evidence(data):
    """Record the rule and current local implementation for a newly run comparison."""
    root = Path(__file__).resolve().parents[2]
    paths = (
        "src/projects/model_pair.py", "src/projects/trained.py", "src/paper/calendar.py",
        "src/paper/matching/rules.py", "src/paper/matching/order_lifecycle.py",
        "src/paper/matching/volume_policy.py", "src/paper/fees.py", "src/paper/matching/state_hash.py",
    )
    files = {name: sha256((root / name).read_bytes()).hexdigest() for name in paths}
    return dict(
        decision_rule=dict(
            name="positive_prediction_long_or_cash", version=1,
            condition="score > 0", positive_target=data.max_weight, otherwise_target=0,
            quantity="floor((cash + shares * open) * target / open) - shares",
            lot_size=1, decision_time="cutoff_before_session_commitment",
            execution_price="same_session_open", valuation_price="same_session_close",
            volume_fraction=0.01, remainder="cancel_after_partial_fill",
            liquidity_observation="realized_session_volume_ex_post_cap",
            execution_scope="daily_bar_assumption_without_opening_depth_or_latency",
            fees=dict(market="us", additional_per_unit=data.fee_per_unit),
            budget=data.budget, tools=data.tools,
        ),
        implementation=dict(basis="source_files_at_comparison_time", sha256=digest(files), files=files),
    )


def compare(store, idea, data):
    """Replay two local predictions per session. No model receives a post-cutoff bar."""
    from src.paper.calendar import session
    from src.paper.prices import normalize
    from src.paper.matching.rules import MarketRules
    from src.paper.matching.order_lifecycle import OrderBook, OrderRequest
    from src.paper.matching.volume_policy import market_cap
    from .data_coverage import coverage

    if "candidate" in data:
        return _forward(store, idea, data)
    d = Comparison.model_validate(data)
    if normalize(d.symbol) != (d.symbol, "us") or idea.instruments and d.symbol not in idea.instruments:
        raise ValueError("choose a US listing in this strategy")
    models = [load(store, idea, k) for k in d.models]
    if models[0]["version"] == models[1]["version"] or models[0]["model"]["params"] == models[1]["model"]["params"]:
        raise ValueError("same_model")
    dates = [r.day for r in d.days]
    check = coverage(dict(market="us", source=d.source, symbol=d.symbol, start=dates[0], end=dates[-1], observed=dates))
    if check["expected"] != dates or not check["comparable"]:
        raise ValueError("calendar_mismatch")
    if any(instant(a.cutoff) >= instant(b.cutoff) for a, b in zip(d.days, d.days[1:])):
        raise ValueError("cutoffs must increase by session")
    summaries = []
    rules = MarketRules("us")
    for ref, frozen in zip(d.models, models):
        book = OrderBook()
        rows = []
        calls = shares = 0
        cash = peak = Decimal(str(d.cash))
        max_dd = 0
        fees = Decimal(0)
        eligible = True
        for i, day in enumerate(d.days):
            s = session("us", date.fromisoformat(day.day))
            if (
                instant(day.cutoff).date() != date.fromisoformat(day.day)
                or not instant(day.cutoff) < s.commitment
                or s.closes > datetime.now(UTC)
                or day.outcomes.keys() - set(d.models)
            ):
                raise ValueError("future_or_misaligned_input")
            state = day.outcomes.get(ref, "decision")
            if calls >= d.budget:
                state = "timeout"
            else:
                calls += 1
            if state in ("late", "changed", "violation"):
                eligible = False
            target = score = explanation = None
            quantity = 0
            fee = Decimal(0)
            if state == "decision":
                point = Input(at=day.cutoff, values=day.values)
                explanation = predict(store, idea, frozen["model"], d.features, [point])[0]
                score = explanation["value"]
                target = d.max_weight if score > 0 else 0
                price = Decimal(str(day.open))
                delta = int((cash + price * shares) * Decimal(str(target)) / price) - shares
                side = "buy" if delta > 0 else "sell"
                qty = min(abs(delta), market_cap(day.volume, 0.01, 1))
                if qty:
                    fee = rules.fee(side, qty, day.open) + qty * Decimal(str(d.fee_per_unit))
                    if side == "buy" and qty * price + fee > cash:
                        state = "insufficient_cash"
                        fee = Decimal(0)
                    else:
                        oid = str(i)
                        book.submit(OrderRequest(d.symbol, side, Decimal(abs(delta)), order_id=oid))
                        fill = book.fill(oid, Decimal(qty), price)
                        if qty < abs(delta):
                            book.cancel_order(oid, "volume_limit")
                        quantity = int(fill.qty) * (1 if side == "buy" else -1)
                        shares += quantity
                        cash -= quantity * price + fee
                        fees += fee
                if qty < abs(delta) and state == "decision":
                    state = "volume_limit"
            nav = cash + shares * Decimal(str(day.close))
            peak = max(peak, nav)
            dd = float(nav / peak - 1)
            max_dd = min(max_dd, dd)
            rows.append(
                dict(
                    day=day.day,
                    cutoff=day.cutoff,
                    state=state,
                    score=score,
                    explanation=explanation,
                    cash=float(cash),
                    target=target,
                    quantity=quantity,
                    price=day.open if quantity else None,
                    fee=float(fee),
                    shares=shares,
                    nav=float(nav),
                    drawdown=dd,
                )
            )
        summaries.append(
            dict(
                revision=ref,
                version=frozen["version"],
                calls=calls,
                fees=float(fees),
                rows=rows,
                total_return=rows[-1]["nav"] / d.cash - 1 if eligible else None,
                drawdown=max_dd if eligible else None,
                eligible=eligible,
            )
        )
    return dict(status="historical_paper", input_digest=digest(data), rows=summaries, forward_return=None,
                **_execution_evidence(d))


def _forward(store, idea, data):
    """Pre-register named model versions on two independent existing Paper bindings."""
    from src.config.paths import get_runtime_root
    from .strategy_stages import lock_pair, _linked

    if data["tools"] != [] or type(data["budget"]) is not int or data["budget"] <= 0:
        raise ValueError("local decision budget required")
    result = lock_pair(store, idea, data)
    terms = []
    path = get_runtime_root() / "paper" / "paper.db"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for pin in result["pins"]:
            owner = store.get_idea(pin["idea"])
            if not owner.model_version:
                raise ValueError("missing model version")
            pin["model"] = owner.model_version
            account = _linked(store, owner, pin["binding"])["account_id"]
            row = db.execute(
                """SELECT initial_state,fee_schedule,fee_overrides,base_currency,rules_version
                FROM accounts WHERE id=? AND binding_id=? AND hidden=0""",
                (account, pin["binding"]),
            ).fetchone()
            if not row or json.loads(row[0])["positions"]:
                raise ValueError("account mismatch")
            terms.append(row)
    if terms[0] != terms[1] or result["pins"][0]["model"] == result["pins"][1]["model"]:
        raise ValueError("incompatible model terms")
    return dict(**result, status="pending", terms=digest(terms[0]), cutoff="paper_commitment")


def inspect_pair(store, document):
    """Re-read the underlying forward comparison without changing its gate."""
    from .strategy_stages import paired, _linked, _shadow

    result = paired(store, document)
    data = document["input"]
    traces = []
    for pin in document["result"]["pins"]:
        owner = store.get_idea(pin["idea"])
        if not owner or owner.model_version != pin["model"]:
            return dict(status="version_changed")
        if result["status"] not in ("retain", "review"):
            continue
        row = _shadow(_linked(store, owner, pin["binding"]))
        days = [r for r in row["trace"] if data["start"] <= r["day"] <= data["end"]]
        if row["reason"] or len(days) > data["budget"]:
            return dict(status=row["reason"] or "budget_exhausted")
        traces.append(days)
    if traces and [[r["commitment"] for r in trace] for trace in traces][0] != [r["commitment"] for r in traces[1]]:
        return dict(status="incompatible")
    return dict(**result, traces=traces)
