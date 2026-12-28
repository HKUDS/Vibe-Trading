"""Additional typed inputs archived through the immutable project store."""

from collections import defaultdict
import json
from statistics import mean
from typing import Literal

from .thesis_case import _Model, Ratio, Text
from .thesis_review import instant
from .store import now_iso, canonical_json

from .research_schemas import EVENT, SETTLE, MACRO, COMPARE, SECTION, SCHEMAS as SCHEMAS


class Forecast(_Model):
    event: Text
    probability: Ratio
    closes: Text
    rule: Text
    market: Ratio | None = None
    market_at: Text | None = None
    source: Text
    locator: Text


class Outcome(_Model):
    forecast: Text
    result: Literal["yes", "no", "cancelled"]
    published: Text
    source: Text
    locator: Text


def scan_input(schema, data):
    """Rescan strings and integers without misclassifying known hashes and price fractions.

    Args:
        schema: Validated research schema.
        data: Original user input.

    Returns:
        Scanner copy only. Stored numbers remain exact.
    """
    from copy import deepcopy

    value = deepcopy(data)
    if schema == "desk-comparison/v1":
        from evals.harness.research_arms import fingerprint

        for task, group in value.items():
            for record in group.values():
                receipt = record.get("receipt")
                if isinstance(receipt, dict) and receipt.get("task_sha256") == fingerprint(task):
                    receipt.pop("task_sha256")
    else:
        panel = schema == "panel-part/v1"
        prices = ("open", "high", "low", "close")
        fields = prices if panel else (*prices, "vwap", "volume")
        for bar in value.get("records" if panel else "bars", []):
            if panel and bar.get("kind") != "bar":
                continue
            for field, n in bar.items():
                if field in fields and type(n) is float and abs(n) < 1e12:
                    bar[field] = round(n, 8)
        # Only validated bounded floating point measurements, never strings or IDs.
        def measure(n):
            return round(n, 8) if type(n) is float and abs(n) < 1e12 else n

        if schema == "operating-sheet/v1":
            # Only after workbook._SHEET_PROOF. Keep the complete submitted mapping,
            # original cells, prose, integer identifiers and evidence under inspection.
            def measurements(item):
                if isinstance(item, list):
                    return [measurements(v) for v in item]
                if isinstance(item, dict):
                    return {k: measurements(v) for k, v in item.items()}
                return measure(item)

            for row in value["result"]["rows"]:
                for key in ("delta", "surprise", "valuation", "annual_revenue"):
                    if key in row:
                        row[key] = measurements(row[key])
                if row.get("status") == "forecast":
                    row["value"] = measure(row["value"])
            return value
        if schema == "theme/v1":
            for point in value.get("rows", []):
                for k in point["values"].keys() & set(fields):
                    point["values"][k] = measure(point["values"][k])
            for test in value["tests"]:
                test["value"] = measure(test["value"])
        if schema == "event-reaction/v1":
            for bar in value["bars"]:
                for k in ("asset", "benchmark"):
                    bar[k] = measure(bar[k])
        if schema == "trained-model/v1":

            for row in [*value.get("samples", []), *value.get("predict", [])]:
                row["values"] = [measure(n) for n in row["values"]]
                if "label" in row:
                    row["label"] = measure(row["label"])
    return dict(input=value)


def validate(store, idea, schema, data):
    """Enforce server-clock deadlines and unique outcomes under project lock.

    Args:
        store: Locked project store.
        idea: Parent idea.
        schema: Record kind.
        data: Submitted payload.

    Returns:
        Validated record and derived results.
    """
    from .research_schemas import EXTENSIONS

    if schema in EXTENSIONS:
        from . import outlook, trained, model_pair, factor_search, updates, risk_rules, impact

        from . import materials
        from . import reaction
        from . import divergence

        from . import panel
        from . import panel_trial, chart_notes, decisions, inquiry

        handler = {
            inquiry.SCHEMA: inquiry.run,
            "decision-review/v1": decisions.explain,
            "chart-note/v1": chart_notes.annotate,
            "call-stream/v1": outlook.transcript,
            "panel-review/v1": panel_trial.wrapup,
            "panel-rule/v1": panel_trial.compile_rule,
            "panel-part/v1": panel.part,
            "history-panel/v1": panel.freeze,
            "supply-links/v1": materials.relations,
            "stage-diff/v1": divergence.compare,
            "prediction-change/v1": trained.explain,
            "event-reaction/v1": reaction.study,
            "quarter-material/v1": materials.quarter,
            "evidence-grid/v1": materials.grid,
            "news-editions/v1": updates.news,
            "ownership/v1": updates.form4,
            "theme/v1": updates.theme,
            "short-cost/v1": risk_rules.borrow,
            "cooldown/v1": risk_rules.pause,
            "claim-recall/v1": impact.recall,
            "evidence-impact/v1": impact.impact,
            "target-review/v1": impact.recommend,
            "call-guidance/v1": outlook.guidance,
            "consensus-history/v1": outlook.consensus,
            "trained-model/v1": trained.train,
            "model-pair/v1": model_pair.compare,
            "factor-search/v1": factor_search.run,
        }[schema]
        return dict(input=data, result=handler(store, idea, data))
    if schema in (COMPARE, SECTION):
        from .disclosure import standalone

        return standalone(store, idea, schema, data)
    if schema == "desk-comparison/v1":
        from evals.harness.research_arms import evaluate_recordings

        return dict(input=data, result=evaluate_recordings(data))
    if schema == "factor-bars/v1":
        if not data["bars"] or not isinstance(data["bars"], list) or not all(isinstance(r, dict) for r in data["bars"]):
            raise ValueError("expected a bar panel")
        return dict(input=data)
    if schema == "factor-increment/v1":
        from src.factors.incremental import compare_increment

        payload = data
        if "bar_revisions" in data:
            refs = data["bar_revisions"]
            if "bars" in data or not isinstance(refs, list) or not 1 <= len(refs) <= 256 or len(refs) != len(set(refs)):
                raise ValueError("invalid panel references")
            bars = []
            for key in refs:
                rev = store.get_revision(key)
                if (
                    not rev
                    or rev.idea_id != idea.idea_id
                    or rev.project_id != idea.project_id
                    or rev.schema != "factor-bars/v1"
                ):
                    raise ValueError("invalid panel revision")
                bars.extend(json.loads(rev.content)["input"]["bars"])
            payload = dict(data, bars=bars)
        result = compare_increment(payload)
        if len(canonical_json(result)) > 120000:
            for day in result["coverage"]:
                day["member_count"] = len(day.pop("members"))
        return dict(input=data, result=result)
    if schema == "data-coverage/v1":
        from .data_coverage import coverage

        return dict(input=data, result=coverage(data))
    if schema == "forward-pair/v1":
        from .strategy_stages import lock_pair

        return dict(input=data, result=lock_pair(store, idea, data))
    if schema == MACRO:
        from src.data_gateway.vintages import replay

        return dict(input=data, result=replay(data))
    now = instant(now_iso())
    if schema == EVENT:
        prediction = Forecast.model_validate(data)
        if instant(prediction.closes) <= now:
            raise ValueError("event already closed")
        if prediction.market is not None and (
            not prediction.market_at or not 0 <= (now - instant(prediction.market_at)).total_seconds() <= 300
        ):
            raise ValueError("cite a contemporaneous market quote within five minutes")
        data = prediction.model_dump()
        key = "event"
    elif schema == SETTLE:
        outcome = Outcome.model_validate(data)
        original = store.get_revision(outcome.forecast)
        if (
            not original
            or original.schema != EVENT
            or original.idea_id != idea.idea_id
            or original.project_id != idea.project_id
        ):
            raise ValueError("unknown forecast")
        closes = instant(json.loads(original.content)["input"]["closes"])
        if not instant(original.created_at) < closes <= instant(outcome.published) <= now:
            raise ValueError("unsettled event or invalid settlement date")
        data = outcome.model_dump()
        key = "forecast"
    else:
        raise ValueError("unknown observation")
    for old in store.list_notes(idea.project_id):
        if old.idea_id == idea.idea_id and old.schema == schema and json.loads(old.content)["input"][key] == data[key]:
            raise ValueError("already recorded")
    return dict(input=data)


def calibration(docs):
    """Score settled events with paired Brier comparisons only.

    Args:
        docs: Verified project revisions for one idea.

    Returns:
        Counts, probability buckets and descriptive scores without rankings.
    """
    outcomes = {
        r["document"]["input"]["forecast"]: r["document"]["input"]["result"] for r in docs if r["schema"] == SETTLE
    }
    scores, paired, buckets = [], [], defaultdict(list)
    pending = cancelled = 0
    for row in docs:
        if row["schema"] != EVENT:
            continue
        event = row["document"]["input"]
        result = outcomes.get(row["revision"])
        if not result:
            pending += 1
        elif result == "cancelled":
            cancelled += 1
        else:
            p, y = event["probability"], int(result == "yes")
            buckets[min(int(p * 10), 9)].append(y)
            scores.append((p - y) ** 2)
            if event.get("market") is not None:
                paired.append((scores[-1], (event["market"] - y) ** 2))
    return dict(
        pending=pending,
        cancelled=cancelled,
        settled=len(scores),
        missing_market=len(scores) - len(paired),
        brier=mean(scores) if scores else None,
        paired=len(paired),
        paired_brier=mean(x for x, _ in paired) if paired else None,
        market_brier=mean(x for _, x in paired) if paired else None,
        buckets=[
            dict(lower=i / 10, upper=(i + 1) / 10, count=len(v), frequency=mean(v)) for i, v in sorted(buckets.items())
        ],
    )
