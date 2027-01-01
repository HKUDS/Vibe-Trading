"""Pinned, non-executable annotations of selected, verified daily chart marks."""

import json
from typing import Literal
from pydantic import Field
from .thesis_case import Text, _Model, _ref
from .trained import digest
from src.portfolio.review_selection import marks, SelectionRange


class Annotation(_Model):
    trial: Text
    start: Text
    end: Text
    day: Text
    text: Text
    evidence: str = ""
    previous: str = ""
    threshold: float | None = Field(default=None, ge=0, le=1)
    zone: Literal["America/New_York"] = "America/New_York"
    adjustment: Literal["raw"] = "raw"
    action: Literal["suggest", "save", "pause"] = "suggest"


def annotate(store, idea, data):
    d = Annotation.model_validate(data)
    t = json.loads(_ref(store, idea, d.trial, "panel-trial/v1").content)["result"]
    pin = SelectionRange(run=t["run"], report=t["report"], start=d.start, end=d.end)
    verified = marks(pin)
    selected = next((v for v in verified["rows"] if v["at"][:10] == d.day), None)
    if not selected:
        raise ValueError("choose a visible point")
    if d.evidence:
        source = store.get_revision(d.evidence)
        if not source or source.project_id != idea.project_id or source.idea_id != idea.idea_id:
            raise ValueError("select local evidence")
        doc = json.loads(source.content)
        first = doc.get("result", {}).get("first")
        if first and (first["day"] != d.day or doc["result"].get("version") != t["version"]):
            raise ValueError("check divergence evidence")
    prior = {}
    if d.previous:
        old = json.loads(_ref(store, idea, d.previous, "chart-note/v1").content)
        if any(data.get(k) != old["input"].get(k) for k in ("trial", "start", "end")):
            raise ValueError("select same chart version")
        prior = old["result"]
    peak = 0.0
    hits = []
    for row in verified["rows"]:
        peak = max(peak, row["equity"])
        if peak and d.threshold is not None and 1 - row["equity"] / peak >= d.threshold:
            hits.append(row["at"][:10])
    return dict(
        run=t["run"],
        report=t["report"],
        version=t["version"],
        symbol=t["symbol"],
        panel=t["panel"],
        point=selected,
        window=digest(verified),
        hits=hits,
        added=sorted(set(hits) - set(prior.get("hits", []))),
        removed=sorted(set(prior.get("hits", [])) - set(hits)),
        status=d.action,
        zone=d.zone,
        adjustment=d.adjustment,
    )
