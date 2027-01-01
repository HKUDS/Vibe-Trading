"""Trace a dated item to prior claims, factors and local review receipts."""

import json
from datetime import date
from typing import Literal
from pydantic import Field

from .thesis_case import _Model, Text, CASE, REVIEW, FACTS, _ref
from .thesis_review import instant
from .trained import digest
from .updates import Test, passed, _subject
from src.portfolio.paper_book import Marks


class Target(_Model):
    valid_until: str = ""
    replaces: str = ""
    revoke: bool = False
    symbol: Text
    weight: float = Field(ge=-1, le=1)
    mode: Literal["absolute", "increment"]
    day: Text
    source: Text
    revision: Text


def recommend(store, idea, data):
    """Pin an explicit user assumption to a thesis or a research result."""
    from src.portfolio.review_market import identity

    d = Target.model_validate(data)
    _subject(idea, d.symbol)
    source = store.get_revision(d.revision)
    if (
        not source
        or source.idea_id != idea.idea_id
        or source.schema
        not in (
            CASE,
            REVIEW,
            "trained-model/v1",
            "model-pair/v1",
            "call-guidance/v1",
            "consensus-history/v1",
            "theme/v1",
            "panel-paper/v1",
            "panel-trial/v1",
            "panel-rule/v1",
            "cooldown/v1",
            "sequence-alert/v1",
            "evidence-impact/v1",
            "evidence-grid/v1",
        )
    ):
        raise ValueError("pin the supporting project revision on this idea (e.g. theme/v1 or thesis-case/v1, not a plain note or project ID)")
    evidence = json.loads(source.content)
    document = evidence["input"]
    if source.schema == REVIEW:
        document = json.loads(_ref(store, idea, document["case_ref"], CASE).content)["input"]
    observed = document.get("instrument", document.get("symbol"))
    if (
        not identity(d.symbol)
        or observed
        and observed != d.symbol
        or d.mode == "absolute"
        and d.weight < 0
        or date.fromisoformat(d.day) < instant(source.created_at).date()
        or source.schema == "theme/v1"
        and d.symbol not in evidence["result"]["members"]
    ):
        raise ValueError("unsupported target identity or date")
    if d.valid_until and date.fromisoformat(d.valid_until) < date.fromisoformat(d.day):
        raise ValueError("invalid target expiry")
    if d.revoke and not d.replaces:
        raise ValueError("select the superseded revision")
    if d.replaces:
        earlier = json.loads(_ref(store, idea, d.replaces, "target-review/v1").content)["input"]
        if earlier["symbol"] != d.symbol or earlier["day"] > d.day:
            raise ValueError("invalid replacement")
    if source.schema in ("panel-paper/v1", "panel-trial/v1") and evidence["result"]["symbol"] != d.symbol:
        raise ValueError("listing differs")
    return dict(status="revoked" if d.revoke else "assumption", **d.model_dump())


class RecallBasis(_Model):
    revision: Text
    as_of: Text
    query: Text


def recall_basis(store, idea, data):
    """Resolve the exact comparison key from a visible revision of the selected idea."""
    d = RecallBasis.model_validate(data)
    ref = store.get_revision(d.revision)
    at = instant(d.as_of)
    if (not ref or ref.schema not in (CASE, REVIEW, "call-guidance/v1") or
            ref.idea_id != idea.idea_id or ref.project_id != idea.project_id or instant(ref.created_at) > at):
        raise ValueError("choose a visible thesis, review or call guidance revision on this idea")
    entry = json.loads(ref.content)["input"]
    if instant(entry["as_of"]) > at:
        raise ValueError("basis unavailable at the requested cutoff")
    if ref.schema == REVIEW:
        case = _ref(store, idea, entry["case_ref"], CASE)
        entry = json.loads(case.content)["input"]
        if instant(case.created_at) > at or instant(entry["as_of"]) > at:
            raise ValueError("basis unavailable at the requested cutoff")
    test = entry.get("test", entry)
    return dict(instrument=entry["instrument"], currency=entry["currency"],
                metric=test["metric"], scope=test["scope"], definition=test["definition"],
                as_of=d.as_of, query=d.query, basis=d.revision)


class History(_Model):
    basis: Text | None = None
    instrument: Text
    metric: Text
    scope: Text
    definition: Text
    as_of: Text
    currency: Text
    query: Text


def recall(store, idea, data):
    """Prior judgments only. Memory entries never become financial observations."""
    from src.config.paths import get_runtime_root
    from src.memory.store import MemoryStore
    from src.memory.theses import get_thesis
    from src.memory.recall import relevant_notes

    d = History.model_validate(data)
    if d.basis and recall_basis(store, idea, dict(revision=d.basis, as_of=d.as_of, query=d.query)) != data:
        raise ValueError("selected revision and comparison fields differ")
    _subject(idea, d.instrument)
    at = instant(d.as_of)
    rows = []
    for note in store.list_notes(idea.project_id):
        if note.schema not in (CASE, REVIEW, "call-guidance/v1"):
            continue
        for v in store.revisions(note.note_id):
            if instant(v.created_at) > at:
                continue
            doc = json.loads(v.content)
            root = doc["input"]
            entry = root
            if v.schema == REVIEW:
                owner = store.get_idea(v.idea_id)
                entry = json.loads(_ref(store, owner, root["case_ref"], CASE).content)["input"]
            test = entry.get("test", entry)
            if (
                entry["instrument"] != d.instrument
                or entry["currency"] != d.currency
                or instant(root["as_of"]) > at
                or any(test.get(k) != getattr(d, k) for k in ("metric", "scope", "definition"))
            ):
                continue
            outcome = doc.get("alignment", {}).get("test", {}).get("outcome")
            quotes = [r["quote"] for r in entry.get("evidence_refs", [])]
            if v.schema == "call-guidance/v1":
                quotes = [r["quote"] for r in doc["result"]["rows"] if r["bounds"]]
                if doc["result"]["inside"] is not None:
                    outcome = "inside" if doc["result"]["inside"] else "outside"
            claim = entry.get("claim", entry.get("metric"))
            rows.append(
                dict(
                    idea=v.idea_id,
                    revision=v.revision_id,
                    case=root.get("case_ref", v.revision_id),
                    as_of=root["as_of"],
                    claim=claim,
                    quote=quotes,
                    outcome=outcome,
                    matched=d.query.casefold() in " ".join([claim, *quotes]).casefold(),
                )
            )
    rows.sort(key=lambda r: (r["matched"], instant(r["as_of"])), reverse=True)
    memory = MemoryStore(get_runtime_root() / "memory")
    thesis = get_thesis(memory, d.instrument)
    notes = relevant_notes(memory, d.query, {d.instrument})
    return dict(
        status="historical_only",
        rows=rows,
        samples=len({r["case"] for r in rows}),
        failures=len({r["case"] for r in rows if r["outcome"] in ("triggered", "outside")}),
        memory_opened=thesis.opened_at.isoformat() if thesis and thesis.opened_at <= at else None,
        memory_matches=sum(1 for n in notes if getattr(n, "updated_at", None) and n.updated_at <= at),
    )


class Impact(_Model):
    disclosures: list[dict] = Field(default_factory=list, max_length=100)
    cells: list[Text] = Field(default_factory=list, max_length=100)
    instrument: Text
    as_of: Text
    revisions: list[Text] = Field(min_length=1, max_length=20)
    tests: list[Test] = Field(min_length=1, max_length=10)
    logic: Literal["any", "all"]
    ticket: Text | None = None
    snapshot_id: Text | None = None
    paper_account: Text | None = None
    paper_marks: Marks | None = None


def _signals(schema, doc, at):
    entry = doc.get("input", doc)
    result = doc.get("result", {})
    if entry.get("as_of") and instant(entry["as_of"]) > at:
        raise ValueError("future observation")
    if schema == FACTS:
        sources = {s["id"]: s for s in entry["sources"]}
        for row in entry["facts"]:
            s = sources[row["source_id"]]
            if (
                all(s.get(k) and instant(s[k]) <= at for k in ("retrieved_at", "available_at"))
                and row["verification_status"] == "verified"
            ):
                yield row["metric"], row["value"], s.get("excerpt"), s["url"]
    elif schema == "supply-links/v1":
        for link in result["rows"]:
            if link["active"] and link["start"] <= str(at.date()) <= link["end"]:
                yield "relationship", 1, link["quote"], link["source"]
    elif schema == "quarter-material/v1":
        for p in result["materials"]:
            if instant(p["received"]) <= at:
                yield p["kind"], 1, p["excerpt"][:400], p["source"]
    elif schema == "call-stream/v1":
        for v in result["rows"]:
            if v.get("alert") and instant(v["retrieved"]) <= at:
                yield "statement", 1, v["quote"], v["locator"]
    elif schema == "call-guidance/v1":
        for r in result["rows"]:
            if r["bounds"]:
                yield "low", r["bounds"][0], r["quote"], r["locator"]
                yield "high", r["bounds"][1], r["quote"], r["locator"]
    elif schema == "consensus-history/v1" and result.get("selected"):
        yield entry["metric"], result["selected"]["value"], result["selected"]["vintage"], entry["source"]
    elif schema == "news-editions/v1":
        visible = [r for r in result["editions"] if instant(r["received"]) <= at]
        if visible:
            v = visible[-1]
            yield "editions", len(visible), v["excerpt"], entry["source"]
            yield "withdrawn", int(v["status"] == "withdrawn"), v["excerpt"], entry["source"]
    elif schema == "ownership/v1" and not result["gaps"]:
        for metric in ("buys", "sells"):
            yield metric, result[metric], entry["instrument"], [r["accession"] for r in result["rows"] if r["eligible"]]
    elif (
        schema == "filing-section/v1" and instant(entry["retrieved_at"]) <= at and instant(entry["available_at"]) <= at
    ):
        yield "disclosure", 1, entry["excerpt"], entry["url"]
    elif schema == REVIEW:
        yield "triggered", int(doc["alignment"]["test"]["outcome"] == "triggered"), None, entry["case_ref"]


def impact(store, idea, data):
    """Evaluate a compound rule against pinned evidence without dispatching anything."""
    from .decay_scan import _check_locked

    d = Impact.model_validate(data)
    at = instant(d.as_of)
    _subject(idea, d.instrument)
    rows = []
    values = {}
    refs = list(dict.fromkeys(d.revisions))
    identities = set()
    for ref in refs:
        rev = store.get_revision(ref)
        if not rev or rev.project_id != idea.project_id or instant(rev.created_at) > at:
            raise ValueError("select visible evidence")
        doc = json.loads(rev.content)
        entry = doc.get("input", doc)
        symbol = entry.get("instrument", entry.get("subject"))
        if rev.schema == REVIEW:
            symbol = json.loads(_ref(store, store.get_idea(rev.idea_id), entry["case_ref"], CASE).content)["input"][
                "instrument"
            ]
        if rev.schema == "evidence-grid/v1":
            for cell in doc["result"]["rows"]:
                if d.cells and cell["key"] not in d.cells:
                    continue
                if cell["symbol"] != d.instrument or cell["status"] != "verified" or instant(entry["as_of"]) > at:
                    continue
                identities.add(cell["key"])
                metric = cell["question"]
                value = cell["value"] if cell["value"] is not None else 1
                rows.append(
                    dict(
                        revision=ref,
                        metric=metric,
                        value=value,
                        quote=cell["answer"],
                        source=cell["revision"],
                        idea=rev.idea_id,
                        at=rev.created_at,
                    )
                )
                values[metric] = (instant(rev.created_at), value)
            continue
        if symbol != d.instrument:
            raise ValueError("instrument mismatch")
        if rev.schema == "news-editions/v1":
            visible = [v for v in doc["result"]["editions"] if instant(v["received"]) <= at]
            identity = digest([rev.schema, entry["source"], entry["event"], visible])
        else:
            identity = ref
        if identity in identities:
            continue
        identities.add(identity)
        for metric, value, quote, source in _signals(rev.schema, doc, at):
            rows.append(
                dict(
                    revision=ref,
                    metric=metric,
                    value=value,
                    quote=quote,
                    source=source,
                    idea=rev.idea_id,
                    at=rev.created_at,
                )
            )
            if metric not in values or instant(rev.created_at) >= values[metric][0]:
                values[metric] = (instant(rev.created_at), value)
    checks = []
    for t in d.tests:
        v = values.get(t.metric, (None, None))[1]
        checks.append(dict(**t.model_dump(), actual=v, matched=passed(t, v) if v is not None else None))
    triggered = (all if d.logic == "all" else any)(c["matched"] for c in checks)
    status = "pending_review" if triggered else "unknown" if any(c["matched"] is None for c in checks) else "clear"
    affected = []
    for note in store.list_notes(idea.project_id):
        if note.schema not in (CASE, "trained-model/v1", "thesis-strategy/v1") or instant(note.created_at) > at:
            continue
        content = json.loads(note.content)["input"]
        owner = store.get_idea(note.idea_id)
        features = content.get("features", [])
        if (
            content.get("instrument") == d.instrument
            or (owner and d.instrument in owner.instruments)
            or any(":" + d.instrument + ":" in k for k in features)
        ):
            affected.append(
                dict(idea=note.idea_id, revision=note.revision_id, claim=content.get("claim"), features=features)
            )
    result = dict(
        rows=rows,
        checks=checks,
        affected=affected,
        status=status,
        key=digest([d.instrument, sorted(identities), d.logic, checks, d.snapshot_id, d.ticket]),
        authority=False,
    )
    if idea.kind != "hypothesis":
        result["decay"] = _check_locked(store, idea.idea_id)
    result["watch"] = []
    seen = set()
    for note in store.list_notes(idea.project_id):
        if note.schema != "research-watch/v1" or instant(note.created_at) > at or note.idea_id in seen:
            continue
        config = json.loads(note.content)
        seen.add(note.idea_id)
        if d.instrument in config["members"]:
            result["watch"].append(
                dict(idea=note.idea_id, revision=note.revision_id, rule=config["rule"], scope=config.get("scope"))
            )
    if d.disclosures and not (d.snapshot_id or d.paper_account):
        raise ValueError("choose the matching portfolio snapshot")
    if d.snapshot_id or d.paper_account or d.paper_marks:
        from src.portfolio.review_market import identity
        from src.portfolio.service import PortfolioService

        snap = PortfolioService().review(dict(snapshot_id=d.snapshot_id, disclosures=d.disclosures,
                                             paper_account=d.paper_account,
                                             paper_marks=d.paper_marks.model_dump(mode="json") if d.paper_marks else None))
        if instant(snap["as_of"]) > at:
            raise ValueError("future holdings")
        result["holdings"] = [r for r in snap["book"]["rows"] if r["symbol"] == d.instrument]
        result["indirect"] = [
            v
            for r in snap["book"]["lookthrough"]
            if r["id"] == identity(d.instrument)
            for v in r["contributions"]
            if v.get("fund")
        ]
        result["residual"] = snap["book"]["residual"]
        result["portfolio"] = dict(snapshot_id=snap["snapshot_id"], paper_account=d.paper_account,
                                   as_of=snap["as_of"], mode="read_only")
        if d.paper_account:
            result["key"] = digest([d.instrument, sorted(identities), d.logic, checks, snap["snapshot_id"], d.ticket])
    key_basis = [result["key"], result["watch"], result.get("indirect"), result["affected"]]
    if d.paper_account:
        key_basis.append(result["portfolio"])
    result["key"] = digest(key_basis)
    if d.ticket:
        from src.scheduling.inbox import snapshot

        items = snapshot(ticket_id=d.ticket, for_chat=True)["items"]
        if len(items) != 1 or items[0]["symbol"] != d.instrument:
            raise ValueError("ticket mismatch")
        result["receipt"] = {k: items[0].get(k) for k in ("id", "state", "updated", "reason", "rule")}
    return result
