"""Validated, revision-pinned project research. Only the host derives results."""

from datetime import date, datetime, timedelta, timezone
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .financial_facts import SCHEMA_VERSION as FACTS, encode_financial_facts
from .store import canonical_json
from .thesis_review import SCALES, align, instant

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


Driver = Literal["gross_margin", "revenue_growth", "capex_pct_revenue"]


class Inverse(_Model):
    price: float = Field(gt=0)
    low: float
    high: float
    currency: Text
    scale: Text
    diluted_shares: float = Field(gt=0)


class _Rule(_Model):
    metric: Driver
    frequency: Literal["quarter"]
    scope: Text
    definition: Text
    window: list[_Window] = Field(min_length=1, max_length=40)
    op: Literal["lt", "le", "gt", "ge"]
    value: float
    consecutive: int = Field(ge=1)
    mode: Literal["alert", "prediction"]


class _Scenario(_Model):
    id: Text
    values: list[float]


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
    driver: Driver
    inverse: Inverse | None = None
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


class PriceCheck(_Model):
    """Reprice a saved baseline with one constant driver, without copying other assumptions."""

    inverse_of: Text
    driver: Driver
    inverse: Inverse


def _price_input(store, idea, request):
    """Use only the original baseline. Never repurpose a stress path as another driver."""
    original = json.loads(_ref(store, idea, request.inverse_of, CASE).content)
    case = Case.model_validate(original["input"])
    if case.review_ref or original["valuation"]["gaps"] or not case.scenarios:
        raise ValueError("select an original valued thesis with a complete base path")
    driver = request.driver
    base = case.scenarios[0]
    if driver != case.driver:
        case.drivers[case.driver] = base.values
        base = _Scenario(id="base", values=case.drivers.pop(driver))
    case.scenarios = [base]
    case.driver = driver
    case.inverse = request.inverse
    case.reason = "inverse:" + request.inverse_of
    return case.model_dump()


class AnnualCase(_Model):
    """Constant user assumptions over a selected annual SEC statement."""

    annual_revision: Text
    instrument: Text
    valuation_date: Text
    claim: Text
    alternative: Text
    supporting: Text
    opposing: Text
    years: int = Field(ge=1, le=30)
    opening_assumptions: dict[str, float] = Field(description=(
        "Only explicitly assumed opening fields in USD millions, named net_working_capital, revolver_balance, "
        "cash, ppe, paid_in_capital or retained_earnings. The simplified model uses revolver_balance for modeled "
        "borrowing. Never substitute a reported debt amount without the user's modeling instruction."
    ))
    drivers: dict[str, float]
    dcf: dict[str, float]
    driver: Driver
    base: float
    stress: float
    basis: Text
    test: _Rule
    inverse: Inverse | None = None
    as_of: Text | None = None


def _annual_input(store, idea, request):
    """Expand one annual USD filing and explicit assumptions into the standard Case.

    Args:
        store: Project note store.
        idea: Selected hypothesis.
        request: User input in millions of dollars and shares.

    Returns:
        Canonical input. The normal validation, pricing and revision checks still apply.
    """
    from .disclosure import _xbrl_cell
    from .thesis_review import _rows
    from src.quantlib.valuation.threestatement import OPENING_REQUIRED_FIELDS

    ref = request.annual_revision
    revision = _ref(store, idea, ref, FACTS)
    cutoff = request.as_of or datetime.now(timezone.utc).isoformat()
    facts = _rows([revision], request.instrument, instant(cutoff))
    end = date.fromisoformat(request.valuation_date)
    cells = {}
    for (metric, kind, start, day, scope), fact in facts.items():
        if day != request.valuation_date or scope != request.test.scope or fact["issue"]:
            continue
        if fact["source"].get("form") not in ("10-K", "10-K/A") or not _xbrl_cell(fact):
            continue
        if kind == "duration" and not 350 <= (end - date.fromisoformat(start)).days <= 375:
            continue
        cells.setdefault(metric, []).append(fact)

    def cell(metric):
        if len(cells.get(metric, [])) != 1:
            raise ValueError(f"select one visible annual SEC cell for {metric} in this filing and scope")
        return cells[metric][0]

    if request.supporting == request.opposing:
        raise ValueError("select distinct supporting and opposing metrics")
    refs = []
    for metric, side in ((request.supporting, "for"), (request.opposing, "against")):
        fact = cell(metric)
        refs.append(dict(revision=ref, locator=fact["source_id"], quote=fact["source_section"], side=side))
    opening = dict(request.opening_assumptions)
    if set(opening) - set(OPENING_REQUIRED_FIELDS):
        raise ValueError("opening_assumptions needs exact field names: net_working_capital for modeled NWC and "
                         "revolver_balance for user-specified modeled borrowing. Neither is inferred from total debt. "
                         "Other available overrides: cash, ppe, paid_in_capital, retained_earnings.")
    mapped = []
    for key in OPENING_REQUIRED_FIELDS:
        if key in opening:
            continue
        row = cell(key)
        if row["dimension"] != "money" or row["currency"] != "USD":
            raise ValueError(f"expected USD for {key}")
        opening[key] = row["normalized"] / 1e6
        mapped.append(key)
    if "revenue" not in mapped:
        raise ValueError("use reported annual revenue for the starting point")
    shares = cell("diluted_shares")
    if shares["dimension"] != "shares" or "diluted_shares" in request.dcf:
        raise ValueError("diluted_shares must come from the selected filing")
    n = request.years
    return dict(instrument=request.instrument, as_of=cutoff, valuation_date=request.valuation_date,
                currency="USD", scale="millions", claim=request.claim, alternative=request.alternative,
                evidence_refs=refs, facts=[ref], mapped=mapped, test=request.test.model_dump(),
                driver=request.driver, unit="ratio", periods=list(range(end.year + 1, end.year + 1 + n)),
                opening=opening, drivers={key: [v] * n for key, v in request.drivers.items()},
                dcf=dict(request.dcf, diluted_shares=shares["normalized"] / 1e6),
                scenarios=[dict(id="base", values=[request.base] * n), dict(id="stress", values=[request.stress] * n)],
                kind="stress", basis=request.basis, baseline_basis=request.basis,
                inverse=request.inverse.model_dump() if request.inverse else None)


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

    def ratio(key, x):
        return -1 < x <= 10 if key == "revenue_growth" else 0 <= x <= 1

    if not ratio(case.test.metric, case.test.value) or any(
        not ratio(case.driver, v) for row in case.scenarios for v in row.values
    ):
        raise ValueError("invalid driver range")
    if set(case.drivers) - (set(DRIVER_REQUIRED_FIELDS) - {case.driver}):
        raise ValueError("only scenario paths may supply the selected driver")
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
    from .valuation_bridge import calculate

    return calculate(case, aligned["opening"], previous=previous)


def _build_case(store, idea, case):
    _check(case, idea)
    originals = _facts(store, idea, case.facts)
    for e in case.evidence_refs:
        from .materials import GRID

        ref = store.get_revision(e.revision)
        if ref and ref.schema == GRID:
            matrix = json.loads(_ref(store, idea, e.revision, GRID).content)
            if instant(matrix["input"]["as_of"]) > instant(case.as_of) or not any(
                r["symbol"] == case.instrument
                and r["status"] == "verified"
                and r["key"] == e.locator
                and any(p["quote"] == e.quote and p.get("role") != "analyst" for p in r["evidence"])
                for r in matrix["result"]["rows"]
            ):
                raise ValueError("choose a verified original grid passage for the issuer")
            continue
        revision = _ref(store, idea, e.revision, FACTS)
        doc = json.loads(revision.content)
        if e.revision in case.facts and e.quote.startswith("us-gaap:"):
            from .disclosure import _xbrl_cell
            from .thesis_review import _rows

            visible = _rows([revision], case.instrument, instant(case.as_of))
            cells = [f for f in visible.values() if not f["issue"] and f["source_id"] == e.locator
                     and f.get("source_section") == e.quote and _xbrl_cell(f)]
            if len(cells) != 1:
                raise ValueError("choose one visible XBRL source_section and its original SEC accession")
            continue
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
        for field in (
            "instrument",
            "valuation_date",
            "currency",
            "scale",
            "periods",
            "driver",
            "drivers",
            "dcf",
            "mapped",
        ):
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
    if case.reason and case.reason.startswith("inverse:"):
        origin = case.reason.removeprefix("inverse:")
        request = PriceCheck(inverse_of=origin, driver=case.driver, inverse=case.inverse)
        if _price_input(store, idea, request) != case.model_dump():
            raise ValueError("a linked inverse cannot change the saved baseline")
        result["inverse_of"] = origin
    return {"input": case.model_dump(), "valuation": result}


def _build_review(store, idea, request):
    original = json.loads(_ref(store, idea, request.case_ref, CASE).content)
    case = Case.model_validate(original["input"])
    cutoff = instant(request.as_of)
    if not instant(case.as_of) <= cutoff <= datetime.now(timezone.utc):
        raise ValueError(f"review cutoff outside visible history: choose an instant from {case.as_of} through "
                         f"{datetime.now(timezone.utc).isoformat()} or request as_of='now' for host receipt time")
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
    from . import cadence

    if schema in (REVIEW, "claim-recall/v1", "evidence-impact/v1") and isinstance(data, dict) and data.get("as_of") == "now":
        data = dict(data, as_of=datetime.now(timezone.utc).isoformat())
    if schema == "claim-recall/v1" and isinstance(data, dict) and "revision" in data:
        from .impact import recall_basis

        data = recall_basis(store, idea, data)
    if schema == CASE and isinstance(data, dict) and "inverse_of" in data:
        data = _price_input(store, idea, PriceCheck.model_validate(data))
    if schema == CASE and isinstance(data, dict) and "annual_revision" in data:
        data = _annual_input(store, idea, AnnualCase.model_validate(data))

    if schema in ("call-guidance/v1", "consensus-history/v1") and not isinstance(data, dict):
        raise ValueError("config.input must be one object for one instrument, metric, target fiscal period and scope, "
                         "not a list of records. Use instrument, metric, period_start, period_end, unit, currency, scope, "
                         "definition, as_of and facts; put call passages in passages (event, occurred, published, retrieved, "
                         "revision, speaker, role, locator, source, excerpt, quote, low, high). "
                         "Different segments or target periods need separate research calls. Unknown public time may be null.")
    if schema == "filing-section/v1" and isinstance(data, dict) and "sec_accession" in data:
        from .sec_materials import filing_section

        data = filing_section(store, idea, data)
        for rec in store.list_notes(idea.project_id):
            if rec.idea_id == idea.idea_id and rec.schema == schema:
                existing = json.loads(rec.content)
                if existing == dict(input=data):
                    return dict(revision=rec.revision_id, created=False, document=existing)
    if schema == "news-editions/v1" and isinstance(data, dict):
        from .updates import news

        # Normalize source precision and retain the first receipt before the
        # standard immutable observation writer computes its content identity.
        result = news(store, idea, data)
        for rec in store.list_notes(idea.project_id):
            if rec.idea_id == idea.idea_id and rec.schema == schema:
                existing = json.loads(rec.content)
                if existing == dict(input=data, result=result):
                    return dict(revision=rec.revision_id, created=False, document=existing)
    if schema == "recover-trial/v1" and isinstance(data, dict):
        from .recovery import recover

        return recover(store, idea, data, source)
    if schema == "basket-replay/v1" and isinstance(data, dict):
        from .panel_trial import execute

        return execute(store, idea, schema, data, source, None)
    if schema in cadence.KINDS and isinstance(data, dict):
        return cadence.write(store, idea, schema, data, source)
    if schema == "factor-search/v1" and isinstance(data, dict) and data.get("ancestor") and source != "user":
        raise ValueError("select the source in Projects before a cross-project derivation")
    if schema == "quarter-material/v1" and isinstance(data, dict):
        from .materials import collect

        data = collect(store, idea, data)
    if schema == "ownership/v1" and isinstance(data, dict) and "sec_accession" in data:
        from .updates import collect_ownership

        data = collect_ownership(store, idea, data)
    if schema == "operating-sheet/v1" and isinstance(data, dict):
        from .workbook import workbook

        return workbook(store, idea, config, source)
    if schema == "evidence-impact/v1" and isinstance(data, dict):
        from .impact import impact

        preview = impact(store, idea, data)
        if config.get("confirm") is not True:
            return dict(preview=preview)
        if config.get("digest") != preview["key"]:
            raise ValueError("preview the current evidence again")
        for rec in store.list_notes(idea.project_id):
            if rec.idea_id == idea.idea_id and rec.schema == schema:
                existing = json.loads(rec.content)
                if existing["result"]["key"] == preview["key"]:
                    return dict(revision=rec.revision_id, created=False, document=existing)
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
            if rev.schema in ("factor-bars/v1", "panel-part/v1"):
                continue
            if rev.schema not in (*SCHEMAS, CASE, REVIEW, FACTS, "research-watch/v1", "watch-day/v1", "operating-sheet/v1") or (
                rev.idea_id != idea.idea_id
                and rev.schema not in ("history-panel/v1", "evidence-grid/v1")
                and (
                    rev.schema
                    not in (FACTS, "filing-section/v1", "quarter-material/v1", "call-guidance/v1", "news-editions/v1")
                    or idea.kind != "hypothesis"
                )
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
            if row["schema"] == "model-pair/v1" and "pins" in row["document"]["result"]:
                from .model_pair import inspect_pair

                row["comparison"] = inspect_pair(store, row["document"])
            if row["schema"] == "forward-pair/v1":
                row["comparison"] = paired(store, row["document"])
            elif row["schema"] == "factor-search/v1":
                search = row["document"]["result"]
                if search["status"] != "sealed":
                    for attempt in search["attempts"][search.get("prior_attempts", 0) :]:
                        extra["attempts"].append(
                            dict(
                                revision=row["revision"],
                                candidate=attempt["expression"],
                                status=attempt["status"],
                                round=attempt["round"],
                                spec=attempt["spec"],
                            )
                        )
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
