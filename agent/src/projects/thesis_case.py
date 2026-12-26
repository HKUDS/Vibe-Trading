"""Validated, revision-pinned project research. Only the host derives results."""

from datetime import date, datetime, timedelta, timezone
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .financial_facts import SCHEMA_VERSION as FACTS, encode_financial_facts
from .store import canonical_json
from .thesis_review import SCALES, align, instant
from .valuation_bridge import calculate

CASE = "thesis-case/v1"
REVIEW = "thesis-review/v1"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Ratio = Annotated[float, Field(ge=0, le=1)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True)


class _Evidence(_Model):
    revision: Text
    locator: Text
    quote: Text
    side: Literal["for", "against"]


class _Window(_Model):
    start: Text
    end: Text
    due: Text


class _Rule(_Model):
    metric: Literal["gross_margin"]
    frequency: Literal["quarter"]
    scope: Text
    definition: Text
    window: list[_Window] = Field(min_length=1, max_length=40)
    op: Literal["lt", "le", "gt", "ge"]
    value: Ratio
    consecutive: int = Field(ge=1)
    mode: Literal["alert", "prediction"]


class _Scenario(_Model):
    id: Text
    values: list[Ratio]


class Case(_Model):
    """One company's thesis, with a frozen model in the same revision."""

    instrument: Annotated[str, Field(pattern=r"^[A-Za-z0-9^][A-Za-z0-9.^:_=-]{0,63}$")]
    as_of: Text
    valuation_date: Text
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    scale: Text
    claim: Text
    alternative: Text
    evidence_refs: list[_Evidence]
    facts: list[Text]
    mapped: list[Text]
    test: _Rule
    driver: Literal["gross_margin"]
    unit: Literal["ratio"]
    periods: list[int] = Field(min_length=1, max_length=30)
    opening: dict[str, float] = {}
    drivers: dict[str, list[float]] = {}
    dcf: dict[str, float] = {}
    scenarios: list[_Scenario] = []
    basis: Text | None = None
    baseline_basis: Text | None = None
    kind: Literal["stress", "forecast", "direction"]
    review_ref: Text | None = None
    reason: Text | None = None


class Review(_Model):
    """Exact version and new observation revisions, never a mutable latest pointer."""

    case_ref: Text
    peers: list[Text] = Field(default_factory=list, max_length=50)
    claims: list[dict] = Field(default_factory=list, max_length=50)
    observations: list[Text] = Field(max_length=50)
    as_of: Text


def _check(case, idea):
    from src.quantlib.valuation.threestatement import DRIVER_REQUIRED_FIELDS, OPENING_REQUIRED_FIELDS
    from src.quantlib.valuation.dcf import DCF_BASE_REQUIRED_FIELDS, DCF_TARGET_STRUCTURE_FIELDS

    if idea.instruments and case.instrument not in idea.instruments:
        raise ValueError("instrument outside idea")
    at = instant(case.as_of)
    day = date.fromisoformat(case.valuation_date)
    if day > at.date() or at > datetime.now(timezone.utc) or case.scale not in SCALES:
        raise ValueError("invalid valuation date, cutoff or scale")
    if case.periods != list(range(day.year + 1, day.year + 1 + len(case.periods))):
        raise ValueError("use consecutive forecast years after valuation date")
    if {e.side for e in case.evidence_refs} != {"for", "against"}:
        raise ValueError("cite supporting and opposing evidence")
    if len(set(case.facts)) != len(case.facts) or len(set(case.mapped)) != len(case.mapped):
        raise ValueError("duplicate fact or mapping")
    if set(case.opening) - set(OPENING_REQUIRED_FIELDS) or set(case.mapped) - set(OPENING_REQUIRED_FIELDS):
        raise ValueError("unknown opening field")
    if set(case.drivers) - (set(DRIVER_REQUIRED_FIELDS) - {"gross_margin"}):
        raise ValueError("only scenario paths may supply gross margin")
    derived = {
        "total_debt",
        "cash_and_equivalents",
        "ebit",
        "capex",
        "tax_rate",
        "depreciation_amortization",
        "delta_nwc",
    }
    if set(case.dcf) - (
        (set(DCF_BASE_REQUIRED_FIELDS + DCF_TARGET_STRUCTURE_FIELDS) - derived)
        | {"size_premium", "country_risk_premium"}
    ):
        raise ValueError("unknown or derived DCF input")
    if any(len(row) != len(case.periods) for row in [*case.drivers.values(), *(p.values for p in case.scenarios)]):
        raise ValueError("one value per forecast year required")
    if case.scenarios and (
        case.kind == "direction"
        or case.scenarios[0].id != "base"
        or len({p.id for p in case.scenarios}) != len(case.scenarios)
    ):
        raise ValueError("use unique sized paths with base first")
    previous = None
    for window in case.test.window:
        start, end = date.fromisoformat(window.start), date.fromisoformat(window.end)
        if (
            not 83 <= (end - start).days <= 97
            or (previous and start != previous + timedelta(days=1))
            or instant(window.due).date() < end
            or end <= at.date()
        ):
            raise ValueError("use contiguous future quarterly windows and explicit disclosure deadlines")
        previous = end
    if case.test.consecutive > len(case.test.window):
        raise ValueError("test exceeds window")


def _ref(store, idea, ref, schema):
    rev = store.get_revision(ref)
    if (
        not rev
        or rev.project_id != idea.project_id
        or rev.schema != schema
        or (schema != FACTS and rev.idea_id != idea.idea_id)
    ):
        raise ValueError(f"invalid {schema} revision in this project: {ref}")
    return rev


def _facts(store, idea, refs):
    return [_ref(store, idea, r, FACTS) for r in sorted(set(refs))]


def _priced(case, aligned, previous=None):
    if aligned["gaps"]:
        return dict(scenarios=[], gaps=aligned["gaps"])
    return calculate(case, aligned["opening"], previous=previous)


def _build_case(store, idea, case):
    _check(case, idea)
    originals = _facts(store, idea, case.facts)
    for e in case.evidence_refs:
        doc = json.loads(_ref(store, idea, e.revision, FACTS).content)
        if doc["subject"] != case.instrument or not any(
            s["id"] == e.locator
            and e.quote in str(s.get("excerpt") or "")
            and s.get("method")
            and instant(s.get("available_at")) <= instant(s.get("retrieved_at")) <= instant(case.as_of)
            for s in doc["sources"]
        ):
            raise ValueError("evidence needs an exact source ID, original excerpt, issuer and visible dates")
    aligned = align(case, originals, [], instant(case.as_of))
    result = _priced(case, aligned)
    if case.review_ref:
        review = json.loads(_ref(store, idea, case.review_ref, REVIEW).content)
        previous = json.loads(_ref(store, idea, review["input"]["case_ref"], CASE).content)
        prior = Case.model_validate(previous["input"])
        b = review["alignment"]
        if not case.reason or instant(case.as_of) < instant(review["input"]["as_of"]):
            raise ValueError("revision needs a reason and a cutoff after review")
        for field in ("instrument", "valuation_date", "currency", "scale", "periods", "drivers", "dcf", "mapped"):
            if getattr(case, field) != getattr(prior, field):
                raise ValueError("incomparable revision: " + field)
        if (
            case.opening != b["opening"]
            or case.test.scope != prior.test.scope
            or set(case.facts) != set(prior.facts + review["input"]["observations"])
        ):
            raise ValueError("retain exactly the reviewed facts, scope and opening")
        if case.scenarios == prior.scenarios and case.claim == prior.claim and case.test == prior.test:
            raise ValueError("no thesis change")
        if not b["gaps"] and not review["valuation"]["gaps"] and not result["gaps"]:
            result = _priced(case, aligned, (prior, b["opening"]))
            if previous["valuation"].get("version") == result.get("version") and "impact" in result:
                a, b_value, c = [
                    v["scenarios"][0]["per_share"] for v in (previous["valuation"], review["valuation"], result)
                ]
                result["bridge"] = dict(A=a, B=b_value, C=c, facts=b_value - a, assumptions=c - b_value, total=c - a)
            else:
                result["gaps"].append("model version mismatch")
    return {"input": case.model_dump(), "valuation": result}


def _build_review(store, idea, request):
    original = json.loads(_ref(store, idea, request.case_ref, CASE).content)
    case = Case.model_validate(original["input"])
    cutoff = instant(request.as_of)
    if not instant(case.as_of) <= cutoff <= datetime.now(timezone.utc):
        raise ValueError("review cutoff outside visible history")
    request.observations = sorted(set(request.observations))
    aligned = align(case, _facts(store, idea, case.facts), _facts(store, idea, request.observations), cutoff)
    if not request.observations:
        aligned["gaps"].append("no new observations")
    if not case.mapped:
        aligned["gaps"].append("no mapped financial inputs")
    if original["valuation"]["gaps"]:
        aligned["gaps"].append("baseline unavailable")
    value = _priced(case, aligned, (case, case.opening))
    if value.get("version") and value["version"] != original["valuation"].get("version"):
        value = dict(gaps=["model version mismatch"], scenarios=[])
    from .disclosure import compare

    comparison = compare(_facts(store, idea, case.facts + request.observations + request.peers), cutoff, request.claims)
    return dict(input=request.model_dump(), alignment=aligned, valuation=value, comparison=comparison)


def prepare(store, idea, schema, payload):
    """Build the authoritative content before hashing under the note lock.

    Args:
        store: Project store.
        idea: Owning idea.
        schema: Case or operating review.
        payload: Untrusted input.

    Returns:
        Canonical content with server-derived results.
    """
    if schema == CASE:
        return _build_case(store, idea, Case.model_validate(payload))
    return _build_review(store, idea, Review.model_validate(payload))


def write(store, idea, config, source):
    """Persist financial evidence, thesis or review through the normal note guards.

    Args:
        store: Project store.
        idea: Owning idea.
        config: Schema and structured input.
        source: Authenticated writer type.

    Returns:
        Revision ID, creation flag and document.
    """
    schema = config.get("schema")
    data = config.get("input")
    if schema == "verify-report/v1" and isinstance(data, dict):
        from src.reports.verification import verify

        result = verify(data)
        if idea.kind == "strategy":
            from .strategy_stages import stages

            matches = [
                r["bundle"]
                for r in stages(store, idea)["stages"]
                if r.get("bundle", {}).get("summary", {}).get("source") == data["summary"]["source"]
            ]
            if matches:
                if not any(b["sha256"] == result["sha256"] for b in matches):
                    raise ValueError("verification differs from linked report")
                result["scope"] = "linked_report"
        return result
    if schema == "research-watch/v1" and isinstance(data, dict):
        from .watch import confirm, preview

        return confirm(store, idea, data, source) if config.get("confirm") is True else preview(store, idea, data)
    from .observations import SCHEMAS

    if schema in SCHEMAS and isinstance(data, dict):
        from .store import now_iso

        if (
            schema == "factor-increment/v1"
            and isinstance(data.get("bars"), list)
            and len(canonical_json(data)) > 100000
        ):
            from .store import _check_note_secrets
            from .observations import scan_input

            if "bar_revisions" in data or len(data["bars"]) > 256000:
                raise ValueError("supply a single panel of at most 256000 bars")
            _check_note_secrets(canonical_json(scan_input(schema, data)), [])
            data = dict(data)
            bars = data.pop("bars")
            refs = []
            for offset in range(0, len(bars), 1000):
                chunk = dict(schema="factor-bars/v1", input=dict(bars=bars[offset : offset + 1000]))
                refs.append(write(store, idea, chunk, source)["revision"])
            data["bar_revisions"] = refs
        rev, created = store.save_note(
            project_id=idea.project_id,
            idea_id=idea.idea_id,
            source=source,
            schema=schema,
            subject=schema + " · " + idea.idea_id,
            data_as_of=now_iso(),
            content=canonical_json(dict(input=data)),
        )
        return dict(revision=rev.revision_id, created=created, document=json.loads(rev.content))
    if schema not in (FACTS, CASE, REVIEW) or not isinstance(data, dict):
        raise ValueError("provide schema and input")
    note_id = None
    if schema == FACTS:
        body = encode_financial_facts(data)
        subject = data["subject"]
        at = config.get("as_of")
        instant(at)
        if idea.instruments and subject not in idea.instruments:
            raise ValueError("instrument outside idea")
        if config.get("previous"):
            prev = _ref(store, idea, config["previous"], FACTS)
            if prev.idea_id != idea.idea_id or json.loads(prev.content)["subject"] != subject:
                raise ValueError("filing series mismatch")
            note_id = prev.note_id
    else:
        at = data.get("as_of")
        body = canonical_json({"input": data})
        subject = schema + " · " + idea.idea_id
        if schema == CASE and data.get("review_ref"):
            review = _ref(store, idea, data["review_ref"], REVIEW)
            note_id = _ref(store, idea, json.loads(review.content)["input"]["case_ref"], CASE).note_id
    rev, created = store.save_note(
        project_id=idea.project_id,
        idea_id=idea.idea_id,
        source=source,
        content=body,
        data_as_of=at,
        schema=schema,
        note_id=note_id,
        subject=subject,
    )
    return dict(revision=rev.revision_id, created=created, document=json.loads(rev.content))


def research(store, idea):
    """Load idea history with separate price reviews or strategy stages.

    Args:
        store: Project store.
        idea: Selected project idea.

    Returns:
        Original versions, outcomes and source material.
    """
    from .observations import SCHEMAS, calibration
    from src.config.paths import get_runtime_root
    from src.memory.store import MemoryStore
    from src.memory.theses import get_thesis

    from .thesis_strategy import TEST, RECHECK, check_result
    trials = []
    documents = []
    prices = {}
    for note in store.list_notes(idea.project_id):
        for rev in store.revisions(note.note_id):
            if rev.schema in (TEST, RECHECK) and rev.idea_id == idea.idea_id:
                record = json.loads(rev.content)
                item = dict(schema=rev.schema, revision=rev.revision_id, created_at=rev.created_at, **record)
                if rev.schema == TEST:
                    try:
                        item["check"] = check_result(store, idea, record)
                    except (KeyError, ValueError, OSError):
                        item["check"] = {"error": "invalid_evidence"}
                trials.append(item)
                continue
            if rev.schema == "factor-bars/v1":
                continue
            if rev.schema not in (*SCHEMAS, CASE, REVIEW, FACTS, "research-watch/v1", "watch-day/v1") or (
                rev.idea_id != idea.idea_id
                and (rev.schema not in (FACTS, "filing-section/v1") or idea.kind != "hypothesis")
            ):
                continue
            doc = json.loads(rev.content)
            documents.append(
                dict(
                    revision=rev.revision_id,
                    idea_id=rev.idea_id,
                    schema=rev.schema,
                    document=doc,
                    created_at=rev.created_at,
                )
            )
            if rev.schema == CASE:
                symbol = doc["input"]["instrument"]
                memory = get_thesis(MemoryStore(get_runtime_root() / "memory"), symbol)
                if memory:
                    prices[symbol] = dict(
                        opened_at=memory.opened_at.isoformat(),
                        benchmark=memory.benchmark,
                        reviews=memory.reviews,
                        entry=memory.entry_price,
                    )
    extra = {}
    if idea.kind == "strategy":
        from .strategy_stages import stages

        extra = stages(store, idea)
        from .strategy_stages import paired

        for row in documents:
            if row["schema"] == "forward-pair/v1":
                row["comparison"] = paired(store, row["document"])
            elif row["schema"] == "factor-increment/v1":
                extra["attempts"].append(
                    dict(
                        revision=row["revision"],
                        candidate=row["document"]["input"]["candidate"],
                        status=row["document"]["result"]["status"],
                        biased=row["document"]["result"].get("biased"),
                    )
                )
    return dict(
        **extra,
        trials=sorted(trials, key=lambda r: r["created_at"], reverse=True),
        calibration=calibration(documents),
        documents=sorted(documents, key=lambda r: r["created_at"], reverse=True),
        prices=prices,
    )
