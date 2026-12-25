"""Additional typed inputs archived through the immutable project store."""

from collections import defaultdict
import json
from statistics import mean
from typing import Literal

from .thesis_case import _Model, Ratio, Text
from .thesis_review import instant
from .store import now_iso

EVENT = "event-forecast/v1"
SETTLE = "event-outcome/v1"
MACRO = "macro-vintages/v1"
SCHEMAS = (EVENT, SETTLE, MACRO)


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
