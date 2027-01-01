"""Compare one held listing across a saved allocation decision and a later local window."""

import json
from datetime import timedelta
from typing import Literal
from pydantic import Field
from src.paper.calendar import next_session, local_day
from src.portfolio.review_market import identity
from src.portfolio.review_events import Import, events
from .thesis_case import Text, _Model, _ref
from .panel import resolve
from .thesis_review import instant


class Decision(_Model):
    review: Text | None = None
    panel: Text | None = None
    through: Text | None = None
    basket: Text | None = Field(None, description="Saved basket-replay revision. Reuse its frozen data and isolated ledger for a historical decision scenario.")
    symbol: Text | None = None
    day: Text | None = Field(None, description="Original signal date, before execution. Omit to select the first common recommendation from two sleeves.")
    target: float | None = Field(None, ge=0, le=1, description="Hypothetical combined stock weight at this decision, e.g. 0.05. The remainder stays in cash.")
    outcome: Literal["unknown", "rejected", "unfilled", "imported"] = "unknown"
    source: str = ""
    evidence: dict | None = None
    fills: list[Text] = Field(default_factory=list, max_length=100)


def explain(store, idea, data):
    d = Decision.model_validate(data)
    if d.basket:
        from .basket_decision import explain as basket_explain

        return basket_explain(store, idea, d)
    if not d.review or not d.panel or not d.through or d.symbol or d.day or d.target is not None:
        raise ValueError("select a dated review, panel and through, or a saved basket with target and source")
    view = json.loads(_ref(store, idea, d.review, "panel-review/v1").content)
    record = view["result"]
    panel, rows = resolve(store, idea, d.panel)
    original = record.get("original")
    start = record.get("as_of")
    if not start or original is None or panel["input"]["membership"] != "historical":
        raise ValueError("reopen a dated decision with an observed target")
    symbol = record["symbol"]
    key = identity(symbol)
    day = local_day("us", instant(start))
    s = next_session("us", day)
    if s.opens <= instant(start):
        s = next_session("us", s.day + timedelta(days=1))
    bars = {r["day"]: r for r in rows if r["symbol"] == symbol and str(s.day) <= r["day"] <= d.through}
    while str(s.day) <= d.through:
        if str(s.day) not in bars:
            return dict(status="missing", reason=str(s.day))
        s = next_session("us", s.day + timedelta(days=1))
    if not bars or d.through not in bars:
        return dict(status="missing", reason="price_window")
    if any(b.get("exit_return") is not None for b in bars.values()):
        raise ValueError("reconcile corporate events first")
    first = next(iter(bars.values()))
    if not first["volume"]:
        return dict(status="missing", reason="suspended")
    entry = first["open"]
    end = bars[d.through]["close"]
    nav = record["nav_usd"]
    base = record["current"]
    fees = view["input"]["review"]["plan"]["fee_bps"] / 10000
    results = []

    def path(name, weight):
        if weight is None:
            return
        q = int((weight - base) * nav / entry)
        fee = abs(q) * entry * fees
        results.append(dict(plan=name, weight=weight, quantity=q, fee=fee, net=q * (end - entry) - fee))

    path("hold", base)
    path("original", original)
    path("manual", record["target"])
    alt = record.get("alternative") or {}
    if alt.get("status") == "feasible":
        orders = [r for r in alt["rows"] if r["id"] == key]
        quantity = sum(r["quantity"] for r in orders)
        charge = sum(r["fee"] for r in orders)
        results.append(
            dict(
                plan="alternative",
                weight=alt["weights"][key],
                quantity=quantity,
                fee=charge,
                net=quantity * (end - entry) - charge,
            )
        )
    actual = None
    if d.outcome != "unknown":
        if not d.source:
            raise ValueError("cite execution or rejection evidence")
        trades = []
        environment = "unfilled"
        if d.outcome == "imported":
            request = Import.model_validate(d.evidence)
            report = events(request)
            if report["conflicts"] or request.currency != "USD" or not d.fills:
                raise ValueError("select verified fills")
            environment = request.environment
            trades = [
                r for r in report["rows"] if r["event"] == "fill" and r["id"] in d.fills and r["symbol"] == symbol
            ]
            if len(trades) != len(d.fills):
                raise ValueError("fill scope mismatch")
        qty = timing = execution = paid = net = 0
        for t in trades:
            at = instant(t["at"])
            bar = bars.get(str(local_day("us", at)))
            if not bar or at <= instant(start):
                raise ValueError("execution outside decision window")
            n = t["quantity"] * (1 if t["side"] == "buy" else -1)
            qty += n
            paid += t["fee"]
            timing += n * (entry - bar["open"])
            execution += n * (bar["open"] - t["price"])
            net += n * (end - t["price"]) - t["fee"]
        sizing = (qty - results[1]["quantity"]) * (end - entry)
        fee = results[1]["fee"] - paid
        actual = dict(
            environment=environment,
            quantity=qty,
            net=net,
            sizing=sizing,
            timing=timing,
            execution=execution,
            fee=fee,
            residual=net - results[1]["net"] - sizing - timing - execution - fee,
        )
    return dict(
        status=d.outcome,
        rows=results,
        actual=actual,
        version=record["version"],
        symbol=symbol,
        scope="increment_vs_hold",
        panel=d.panel,
        review=d.review,
        source=d.source,
    )
