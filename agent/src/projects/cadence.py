"""Opt-in revisions evaluated by the existing scheduler. No account writes."""

from contextlib import closing
from datetime import datetime, date, UTC, timedelta
import json
import logging
from typing import Literal
from pydantic import Field
from .thesis_case import _Model, Text, _ref
from .thesis_review import instant
from .trained import digest
from .store import idea_definition_sha256, canonical_json, ProjectStore

ALERT = "sequence-alert/v1"
WORKFLOW = "evidence-workflow/v1"

KINDS = (ALERT, WORKFLOW)
_OWNER = object()


def now():
    return datetime.now(UTC)


class Window(_Model):
    through: Text
    start: Text
    end: Text
    finished: Text


class Close(_Model):
    day: Text
    close: float | None = Field(default=None, gt=0)
    received: Text
    snapshot_id: str = ""


class Sequence(_Model):
    migrate: str = ""
    revision: Text
    within: int = Field(ge=1, le=60)
    consecutive: int = Field(ge=1, le=60)
    below: float = Field(gt=0)
    freshness: int = Field(ge=1, le=168)
    require_held: bool = True
    source: Text
    closes: list[Close] = Field(min_length=1, max_length=120)


class Control(_Model):
    action: Literal["preview", "enable", "pause", "tick", "update"] = "preview"
    previous: str = ""
    rule: dict | None = None


def sequence(store, idea, rule, at, old, online):
    from src.paper.calendar import next_session, local_day
    from src.portfolio.service import PortfolioService

    if rule.get("chart"):
        from .chart_notes import annotate

        if set(rule) - {"chart", "revision", "migrate"}:
            raise ValueError("use the pinned chart rule")
        source = json.loads(_ref(store, idea, rule["revision"], "chart-note/v1").content)
        state = source["result"]
        if state["status"] != "save" or source["input"].get("threshold") is None:
            raise ValueError("save a numeric drawdown threshold")
        check = annotate(store, idea, source["input"])
        if check["window"] != state["window"] or check["hits"] != state["hits"]:
            raise ValueError("chart changed")
        return dict(
            revision=rule["revision"],
            symbol=state["symbol"],
            version=state["version"],
            window=state["window"],
            rows=[dict(day=day, status="hit") for day in state["hits"]],
            scope="historical_replay",
            zone=state["zone"],
            adjustment=state["adjustment"],
        )
    d = Sequence.model_validate(rule)
    rev = store.get_revision(d.revision)
    if not rev or rev.project_id != idea.project_id or rev.idea_id != idea.idea_id:
        raise ValueError("select local event")
    doc = json.loads(rev.content)
    data = doc["input"]
    symbol = data.get("instrument", "")
    if not symbol.endswith(".US"):
        raise ValueError("US daily closes required")
    if rev.schema == "call-stream/v1":
        visible = [v for v in doc["result"]["rows"] if v.get("alert")]
        if not visible:
            raise ValueError("choose a confirmed management statement")
        event = max(instant(v["retrieved"]) for v in visible)
    elif rev.schema == "call-guidance/v1":
        changes = [r for r in doc["result"]["rows"] if r["change"] and r["role"] == "management"]
        if not changes or max(changes[-1]["change"]) >= 0:
            raise ValueError("latest guidance is not a cut")
        event = instant(data["passages"][changes[-1]["index"]]["retrieved"])
    elif rev.schema == "evidence-impact/v1" and doc["result"].get("status") == "pending_review":
        event = instant(data["as_of"])
    elif rev.schema == "quarter-material/v1" and doc["result"]["materials"]:
        event = max(instant(p["received"]) for p in doc["result"]["materials"])
    else:
        raise ValueError("select visible revision or matched impact")
    marks = {date.fromisoformat(c.day): c for c in d.closes}
    if len(marks) != len(d.closes):
        raise ValueError("duplicate close")
    s = next_session("us", local_day("us", event))
    if s.closes <= event:
        s = next_session("us", s.day + timedelta(days=1))
    rows = []
    streak = 0
    for _ in range(d.within):
        if s.closes > at:
            break
        c = marks.get(s.day)
        valid = (
            c
            and c.close is not None
            and s.closes <= instant(c.received) <= min(at, s.closes + timedelta(hours=d.freshness))
        )
        held = None
        if d.require_held and valid and c.snapshot_id:
            snap = PortfolioService().review(dict(snapshot_id=c.snapshot_id))
            if (
                s.closes <= instant(snap["as_of"]) <= min(at, s.closes + timedelta(hours=d.freshness))
                and not snap["book"]["issues"]
            ):
                held = any(v["symbol"] == symbol and v["weight"] > 0 for v in snap["book"]["rows"])
        match = (
            None if not valid or d.require_held and held is None else c.close < d.below and (held or not d.require_held)
        )
        streak = streak + 1 if match else 0
        rows.append(
            dict(
                day=str(s.day),
                close=c.close if valid else None,
                held=held,
                streak=streak,
                status="unknown" if match is None else "hit" if streak >= d.consecutive else "waiting",
            )
        )
        s = next_session("us", s.day + timedelta(days=1))
    return dict(rows=rows, event=event.isoformat(), symbol=symbol, revision=d.revision)


def receipt(symbol, day, key):
    from src.scheduling.inbox import _db, _insert, Request

    end = date.fromisoformat(day)
    task = Request(symbol=symbol, kind="research", start=end - timedelta(days=30), end=end)
    reason = "sequence_" + key
    with _db(write=True) as db:
        prior = db.execute("SELECT id FROM tickets WHERE reason=?", (reason,)).fetchone()
        return prior[0] if prior else _insert(db, task.model_dump(mode="json"), "review", reason)


def evaluate(store, idea, schema, data):
    c = Control.model_validate(data)
    at = now()
    old = {}
    rule = c.rule
    definition = idea_definition_sha256(idea)
    if c.action != "preview":
        ref = _ref(store, idea, c.previous, schema)
        old = json.loads(ref.content)["result"]
        if any(
            json.loads(n.content)["input"].get("previous") == c.previous
            for n in store.list_notes(idea.project_id)
            if n.schema == schema
        ):
            raise ValueError("refresh latest schedule revision")
        if c.action == "pause":
            return dict(old, status="paused")
        if old["definition"] != definition:
            raise ValueError("review changed strategy")
        if c.action == "enable":
            if c.rule or old["status"] not in ("preview", "paused"):
                raise ValueError("confirm a preview")
            if old["status"] == "preview":
                old = dict(old, runs=[], rows=[], since=at.isoformat())
        elif old["status"] != "enabled":
            raise ValueError("schedule disabled")
        rule = old["rule"]
        if c.action == "update":
            keys = ["closes"]
            if not c.rule or any(k not in keys for k in c.rule):
                raise ValueError("append observations only")
            rule = dict(rule)
            for k, v in c.rule.items():
                if not isinstance(v, list):
                    raise ValueError("append observations")
                rule[k] = rule.get(k, []) + v
    if not rule or c.action == "preview" and c.previous:
        raise ValueError("select a rule")
    enabled = c.action != "preview"
    result = {ALERT: sequence, WORKFLOW: publication}[schema](
        store, idea, rule, at, old, enabled
    )
    key = old.get("key") or digest([idea.idea_id, schema, rule])
    tickets = dict(old.get("tickets", {}))
    if schema == ALERT and rule.get("migrate"):
        original = json.loads(_ref(store, idea, rule["migrate"], ALERT).content)["result"]
        if original["status"] != "paused" or original["symbol"] != result["symbol"]:
            raise ValueError("pause the prior alert before migration")
        if original.get("window") != result.get("window"):
            raise ValueError("select the same alert context")
        previous_hits = {r["day"] for r in original["rows"] if r["status"] == "hit"}
        hits = {r["day"] for r in result["rows"] if r["status"] == "hit"}
        result.update(added=sorted(hits - previous_hits), removed=sorted(previous_hits - hits))
        tickets = {**original.get("tickets", {}), **tickets}
    if enabled and schema == WORKFLOW and rule.get("notify"):
        for row in result["rows"]:
            if row["key"] not in tickets and row["symbol"].endswith(".US"):
                tickets[row["key"]] = receipt(row["symbol"], str(at.date()), digest([key, row["key"]]))
    if enabled and schema == ALERT:
        for row in result["rows"]:
            if row["status"] == "hit" and row["day"] not in tickets:
                tickets[row["day"]] = receipt(result["symbol"], row["day"], digest([key, row["day"]]))
    return dict(
        **result, key=key, rule=rule, definition=definition, status="enabled" if enabled else "preview", tickets=tickets
    )


def write(store, idea, schema, data, source, *, worker=False):
    if source != "user" and data.get("action", "preview") != "preview" or (data.get("action") == "tick") != worker:
        raise ValueError("owner confirmation required")

    return _save(store, idea, schema, data, source)


def _save(store, idea, schema, data, source):
    rev, created = store.save_note(
        project_id=idea.project_id,
        idea_id=idea.idea_id,
        subject=schema + " · " + idea.idea_id,
        source=source,
        schema=schema,
        content=canonical_json(dict(input=data)),
        data_as_of=now().isoformat(),
        _schedule_proof=_OWNER,
    )
    return dict(revision=rev.revision_id, created=created, document=json.loads(rev.content))


def tick():
    """Evaluate only previously confirmed schedules, in the existing host."""
    with closing(ProjectStore()) as store:
        notes = [r for r in store.list_notes() if r.schema in KINDS]
        replaced = {json.loads(n.content)["input"].get("previous") for n in notes}
        for ref in notes:
            if ref.revision_id in replaced or store.get_project(ref.project_id).status != "active":
                continue
            d = json.loads(ref.content)["result"]
            if d["status"] != "enabled":
                continue
            idea = store.get_idea(ref.idea_id)
            if not idea or idea.disabled_at:
                continue
            try:
                write(store, idea, ref.schema, dict(action="tick", previous=ref.revision_id), "user", worker=True)
            except (ValueError, OSError, KeyError):
                logging.getLogger(__name__).warning("Check schedule %s", ref.revision_id)


class Publication(_Model):
    grid: Text
    snapshot_id: str = ""
    desk: Text = "builtin/earnings_research_desk"
    notify: bool = False


def publication(store, idea, rule, at, old, online):
    """Refresh the cited source slots of a saved matrix and pin Desk stages."""
    from src.desk.definitions import _control_stages, load_definition, load_definition_document
    from src.portfolio.service import PortfolioService
    from .materials import GRID, QUARTER, grid, passages
    from .thesis_case import CASE, REVIEW

    d = Publication.model_validate(rule)
    stages = _control_stages(load_definition(d.desk))
    version = digest(load_definition_document(d.desk))
    if old and old["desk_version"] != version:
        raise ValueError("preview updated Desk definition")
    source = json.loads(_ref(store, idea, d.grid, GRID).content)
    refs = list(source["input"]["revisions"])
    notes = store.list_notes(idea.project_id)
    snapshot = PortfolioService().review(dict(snapshot_id=d.snapshot_id)) if d.snapshot_id else None
    if snapshot and instant(snapshot["as_of"]) > at:
        raise ValueError("future holdings")
    rows = []
    saved = {r["slot"]: r for r in old.get("rows", [])}
    outputs = []
    for k, start in enumerate(refs):
        ref = store.get_revision(start)
        if not ref or ref.project_id != idea.project_id:
            raise ValueError("missing initial evidence")
        if ref.schema == QUARTER:
            for revision in sorted(
                (v for v in notes if v.schema == QUARTER and v.idea_id == ref.idea_id and instant(v.created_at) <= at),
                key=lambda r: r.created_at,
            ):
                if json.loads(revision.content)["input"].get("previous") == ref.revision_id:
                    ref = revision
        else:
            ref = store.latest_revision(ref.note_id)
        valuation = next(
            (
                v
                for v in notes
                if v.idea_id == ref.idea_id and v.schema in (CASE, REVIEW) and instant(v.created_at) <= at
            ),
            None,
        )
        # A documented miss is reusable until a new passage becomes visible.
        # Failed reads raise before a row is persisted.
        doc = json.loads(ref.content)
        visible = list(passages(ref.schema, doc, doc.get("input", doc), at))
        key = digest([
            version, ref.revision_id, valuation and valuation.revision_id,
            d.snapshot_id, source["input"]["questions"], visible,
        ])
        if saved.get(k, {}).get("key") == key:
            rows.append(saved[k])
            continue
        check = grid(
            store, idea, dict(revisions=[ref.revision_id], questions=source["input"]["questions"], as_of=at.isoformat())
        )
        symbol = check["rows"][0]["symbol"]
        evidence = [
            dict(question=v["question"], quote=v["answer"], status=v["status"], key=v["key"]) for v in check["rows"]
        ]
        review = json.loads(valuation.content) if valuation else {}
        rows.append(
            dict(
                slot=k,
                idea=ref.idea_id,
                symbol=symbol,
                key=key,
                revision=ref.revision_id,
                prior=start,
                checks=evidence,
                status="verified" if all(v["status"] == "verified" for v in evidence) else "needs_review",
                valuation=valuation and valuation.revision_id,
                impact=review.get("valuation", {}).get("impact"),
                outcome=review.get("alignment", {}).get("test", {}).get("outcome"),
                holdings=[v["id"] for v in snapshot["book"]["rows"] if v["symbol"] == symbol] if snapshot else None,
            )
        )
    for stage in stages:
        outputs.append(
            dict(nodes=list(stage), inputs=[r["key"] for r in rows], version=digest([list(stage), rows, outputs]))
        )
    summary = digest(rows)
    if old.get("summary") == summary and old.get("rows"):
        changed = old["changed"]
    else:
        changed = [r["revision"] for r in rows if saved.get(r["slot"], {}).get("key") != r["key"]]
    return dict(
        rows=rows,
        desk_version=version,
        stages=outputs,
        summary=summary,
        changed=changed,
        report="\n".join(
            f"{r['symbol']} · {r['status']} · {r['revision']} · "
            + " / ".join(str(c["question"]) + " " + str(c["status"]) for c in r["checks"])
            for r in rows
        ),
    )
