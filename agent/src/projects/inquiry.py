"""Discriminating tests, dependency review and local sensitivities for a pinned thesis."""

import json
from datetime import date, datetime, UTC, timedelta
from types import SimpleNamespace
from typing import Literal

from pydantic import Field

from .thesis_case import CASE, REVIEW, Case, Driver, Text, _Model, _Window, _Rule, _facts, _ref, _check
from .thesis_review import _rows, _test, _difference, instant
from .valuation_bridge import calculate

SCHEMA = "research-inquiry/v1"


class Prediction(_Model):
    metric: Driver
    material: Text
    claim: float = Field(description="Decimal ratio, e.g. 18% revenue growth is 0.18, not 18.")
    alternative: float = Field(description="Decimal ratio on the same basis, e.g. 10% is 0.10, not 10.")
    tolerance: float = Field(ge=0, description="Absolute decimal-ratio tolerance. One percentage point is 0.01, not 1.")
    scope: Text
    definition: Text = Field(description=(
        "Use the exact ratio definition. For gross_margin from same-filing US GAAP amounts "
        "use gross_profit/revenue. Never combine issuers, scopes or quarters."
    ))


class Dependency(_Model):
    statement: Text
    revision: Text
    metric: Text
    period: Text
    scope: Text


class Baseline(_Model):
    """A frozen research-only start with no valuation inputs."""

    instrument: Text
    as_of: Text
    claim: Text
    alternative: Text
    facts: list[Text] = Field(default_factory=list, max_length=50)
    reconstruction: bool = Field(default=False, description=(
        "Only for an explicitly requested historical replay by publication time. "
        "Does not represent a forecast recorded at that time."
    ))
    window: list[_Window] = Field(default_factory=list, max_length=40)


class Plan(_Model):
    action: Literal["plan"]
    case_ref: str = ""
    baseline: Baseline | None = Field(default=None, description=(
        "Research-only start when no thesis-case exists. Freeze instrument, as_of, two explanations, "
        "existing financial-facts revision IDs and explicit future quarterly test windows. "
        "Missing evidence or windows saves a deferred plan without inventing a DCF."
    ))
    previous: str = ""
    anomaly: Dependency | None = None
    expectations: list[Prediction] = Field(max_length=12)
    dependencies: list[Dependency] = Field(max_length=40)


class Assess(_Model):
    action: Literal["evaluate"]
    plan: Text
    review: str = ""
    observations: list[Text] = Field(default_factory=list, max_length=50)
    as_of: str = ""
    derive_quarter: bool = Field(default=False, strict=True, description=(
        "Only when requested, derive the final fiscal quarter from verified annual minus nine-month flows. "
        "Keep both exact source revisions and their reporting basis. This is an as-reported calculation, "
        "not a separately published quarterly observation."
    ))


class Scenario(_Model):
    action: Literal["scenario"]
    assessment: Text = Field(description="Exact note_…_rN revision ID returned by evaluate, never narrative text.")
    kind: Literal["fact", "assumption", "scope"]
    field: Text
    value: float | Text
    rationale: Text


def _read(store, idea, revision, schema):
    return json.loads(_ref(store, idea, revision, schema).content)


def _facts_at(store, idea, case):
    return _visible(store, idea, case, case.facts, instant(case.as_of))


def _visible(store, idea, case, refs, cutoff):
    replay = isinstance(case, Baseline) and case.reconstruction
    return _rows(_facts(store, idea, refs), case.instrument, cutoff, reconstruction=replay)


def _quarter_pair(rows, window, scope):
    """Derive comparable final-quarter flows from one annual/interim source pair.

    Args:
        rows: Visible, normalized financial facts for the selected issuer.
        window: Frozen final-quarter start and end.
        scope: Required reporting scope.

    Returns:
        Derived profit and sales with all component references, or no pair when
        periods, currencies, definitions or statement identities do not agree.
    """
    start, end = date.fromisoformat(window.start), date.fromisoformat(window.end)
    if not 60 <= (end - start).days <= 110:
        return None
    candidates = []
    for key, annual_sales in rows.items():
        if key[0:2] != ("revenue", "duration") or key[3:] != (window.end, scope) or annual_sales["issue"]:
            continue
        fiscal = date.fromisoformat(key[2])
        if not 300 <= (end - fiscal).days <= 380 or not 240 <= (start - fiscal).days <= 300:
            continue
        annual = [rows.get((m, "duration", key[2], window.end, scope)) for m in ("gross_profit", "revenue")]
        prior = [rows.get((m + "_ytd", "duration", key[2], str(start - timedelta(days=1)), scope))
                 or rows.get((m, "duration", key[2], str(start - timedelta(days=1)), scope))
                 for m in ("gross_profit", "revenue")]
        if not all(v and not v["issue"] and v["dimension"] == "money" for v in annual + prior):
            continue
        if any(v["currency"] != annual_sales["currency"] for v in annual + prior):
            continue
        if any(a["definition"] != p["definition"] for a, p in zip(annual, prior)):
            continue
        if any(a[k] != b[k] for a, b in (annual, prior) for k in ("revision", "source_id")):
            continue
        components = [dict(metric=v["metric"], revision=v["revision"], locator=v["source_id"],
                           start=v["period_start"], end=v["period_end"], value=float(v["normalized"]),
                           currency=v["currency"], definition=v["definition"],
                           published=v["source"]["available_at"], source=v["source"].get("url"))
                      for v in annual + prior]
        source = max(annual + prior, key=lambda v: instant(v["source"]["available_at"]))["source"]
        pair = [dict(a, normalized=a["normalized"] - p["normalized"], source=source,
                     period_start=window.start, period_end=window.end, components=components,
                     calculation=f'{a["normalized"]} - {p["normalized"]} ({a["currency"]})')
                for a, p in zip(annual, prior)]
        if 0 <= pair[0]["normalized"] <= pair[1]["normalized"] and pair[1]["normalized"] > 0:
            candidates.append(pair)
    return candidates[0] if len(candidates) == 1 else None


def _observations(store, idea, case, refs, cutoff, selected, *, derive_quarter=False):
    """Derive only an explicitly selected margin from a single verified filing."""
    rows = _visible(store, idea, case, refs, cutoff)
    if (not isinstance(case, Baseline) or selected["metric"] != "gross_margin"
            or selected["definition"] != "gross_profit/revenue"):
        return rows
    for window in case.window:
        period = ("duration", window.start, window.end, selected["scope"])
        target = ("gross_margin", *period)
        profit, sales = (rows.get((m, *period)) for m in ("gross_profit", "revenue"))
        if derive_quarter and target not in rows and profit is None and sales is None:
            pair = _quarter_pair(rows, window, selected["scope"])
            if pair:
                profit, sales = pair
        if target in rows or not profit or not sales or profit["issue"] or sales["issue"]:
            continue
        if (profit["dimension"] != "money" or sales["dimension"] != "money"
                or any(profit[k] != sales[k] for k in ("currency", "revision", "source_id"))
                or profit["definition"] != "us-gaap:GrossProfit"
                or sales["definition"] not in ("us-gaap:Revenues", "us-gaap:SalesRevenueNet",
                                               "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax")
                or sales["normalized"] <= 0):
            continue
        rows[target] = dict(
            metric="gross_margin", definition=selected["definition"], dimension="ratio", issue=None,
            normalized=profit["normalized"] / sales["normalized"], source=profit["source"],
            source_id=profit["source_id"], revision=profit["revision"],
            calculation=f'{profit["definition"]} {profit["normalized"]} / {sales["definition"]} '
                        f'{sales["normalized"]} ({sales["currency"]})',
        )
        if profit.get("components"):
            rows[target].update(components=profit["components"],
                                derivation="annual_minus_nine_months_as_reported",
                                calculation=f'({profit["calculation"]}) / ({sales["calculation"]})')
    return rows


def _attach(dep, original):
    matches = [
        (key, f)
        for key, f in original.items()
        if key[0] == dep.metric
        and key[3] == dep.period
        and key[4] == dep.scope
        and f["revision"] == dep.revision
        and not f["issue"]
    ]
    if len(matches) != 1:
        raise ValueError("choose one visible verified fact and its exact period, revision and scope")
    key, fact = matches[0]
    return dict(
        **dep.model_dump(),
        key=list(key),
        value=fact["normalized"],
        unit=fact["dimension"],
        currency=fact["currency"],
        definition=fact["definition"],
        locator=fact["source_id"],
        quote=fact["source"].get("excerpt") or fact.get("source_section"),
        published=fact["source"]["available_at"],
    )


def _baseline(store, idea, value):
    from .updates import _subject

    d = Baseline.model_validate(value)
    _subject(idea, d.instrument)
    try:
        cutoff = instant(d.as_of)
    except (TypeError, ValueError) as exc:
        raise ValueError("baseline.as_of requires an ISO timestamp with a timezone offset, e.g. 2026-12-27T00:00:00+08:00. "
                         "A plain date is not an information cutoff.") from exc
    if cutoff > datetime.now(UTC) or len(set(d.facts)) != len(d.facts):
        raise ValueError("choose a current or historical cutoff and unique fact revisions")
    # Read through the existing owner and schema checks, including a deferred start.
    try:
        _facts(store, idea, d.facts)
    except ValueError as exc:
        raise ValueError("baseline.facts accepts only saved financial-facts/v1 revision IDs from this project. "
                         "Do not include filing-section or source-note IDs.") from exc
    previous = None
    for w in d.window:
        try:
            start, end = date.fromisoformat(w.start), date.fromisoformat(w.end)
        except (TypeError, ValueError) as exc:
            raise ValueError("baseline.window.start and end require dates only in YYYY-MM-DD form, "
                             "e.g. 2027-01-01 and 2027-03-31. Do not append a time or timezone.") from exc
        try:
            deadline = instant(w.due)
        except (TypeError, ValueError) as exc:
            raise ValueError("baseline.window.due requires an ISO timestamp with a timezone offset, "
                             "e.g. 2027-05-31T23:59:59+08:00. start/end remain plain dates.") from exc
        if not 83 <= (end - start).days <= 97 or end <= cutoff.date() or deadline.date() < end:
            raise ValueError("use future quarterly windows and explicit disclosure deadlines")
        if previous and start != previous:
            raise ValueError("use contiguous quarterly windows")
        from datetime import timedelta

        previous = end + timedelta(days=1)
    return d


def _plan(store, idea, d):
    if bool(d.case_ref) == (d.baseline is not None):
        raise ValueError("choose one thesis-case revision or a research-only baseline")
    case = (Case.model_validate(_read(store, idea, d.case_ref, CASE)["input"])
            if d.case_ref else _baseline(store, idea, d.baseline))
    original = _facts_at(store, idea, case)
    anomaly = _attach(d.anomaly, original) if d.anomaly else None
    claims = [_attach(dep, original) for dep in d.dependencies]
    if anomaly:
        claims.append(anomaly)
    used = []
    last = None
    if d.previous:
        prior = _read(store, idea, d.previous, SCHEMA)
        if (
            prior["input"]["action"] != "evaluate"
            or (d.case_ref and prior["input"]["review"] != case.review_ref)
            or (not d.case_ref and ((prior["result"].get("baseline") or {}).get("instrument") != case.instrument))
            or instant(prior["result"]["as_of"]) > instant(case.as_of)
        ):
            raise ValueError("revise the thesis from the assessed review first")
        used = prior["result"]["used"]
        last = prior["result"]["outcome"]
    evidence = [e.model_dump() for e in case.evidence_refs] if d.case_ref else []
    window = case.test.window if d.case_ref else case.window
    tests = []
    for p in d.expectations:
        for n in (p.claim, p.alternative):
            if not (-1 < n <= 10 if p.metric == "revenue_growth" else 0 <= n <= 1):
                raise ValueError("expectations.claim and alternative are decimal ratios: 18%=0.18, 10%=0.10. "
                                 "tolerance of one percentage point is 0.01. Values are never silently rescaled.")
        comparable = [
            f
            for k, f in original.items()
            if not f["issue"]
            and k[0] == p.metric
            and k[4] == p.scope
            and f["definition"] == p.definition
            and f["dimension"] == "ratio"
        ]
        distance = abs(p.claim - p.alternative) - 2 * p.tolerance
        key = [p.metric, p.scope, p.definition]
        seen = key in used
        tests.append(
            dict(
                **p.model_dump(),
                distance=distance,
                prior_samples=len(comparable),
                repeated=seen,
                eligible=distance > 1e-12,
                key=key,
            )
        )
    # Prefer a new contrast when the last test was inconclusive. Then prefer a comparable history.
    choice = max(
        (t for t in tests if t["eligible"]),
        key=lambda t: (
            not t["repeated"] if last in ("unknown", "neither") else True,
            bool(t["prior_samples"]),
            t["distance"],
        ),
        default=None,
    )
    return dict(
        status="planned" if choice and claims and window else "deferred",
        claim=case.claim,
        alternative=case.alternative,
        evidence=evidence,
        dependencies=claims,
        anomaly=anomaly,
        instrument=case.instrument,
        as_of=case.as_of,
        window=[w.model_dump() for w in window],
        baseline=case.model_dump() if not d.case_ref else None,
        previous_outcome=last,
        used=used,
        tests=tests,
        selected=choice if claims and window else None,
        reason=None if choice and claims and window else "need_distinct_predictions_evidence_and_window",
    )


def _measure(case, incoming, selected, cutoff):
    # Keep the case's exact quarterly windows and point-in-time validation.
    if isinstance(case, Case):
        test = case.test.model_copy(update={k: selected[k] for k in ("metric", "scope", "definition")})
    else:
        test = _Rule(metric=selected["metric"], frequency="quarter", scope=selected["scope"],
                     definition=selected["definition"], window=case.window, op="ge", value=0.,
                     consecutive=1, mode="prediction")
    test = test.model_copy(update={"op": "ge", "value": 0.0})
    result = _test(SimpleNamespace(test=test, as_of=case.as_of), incoming, cutoff)
    rows = []
    for obs in result["observations"]:
        fact = obs["fact"] or {}
        v = fact.get("normalized") if not obs["issue"] else None
        rows.append(
            dict(
                period=obs["period"],
                issue=obs["issue"],
                value=v,
                revision=fact.get("revision"),
                locator=fact.get("source_id"),
                quote=fact.get("source", {}).get("excerpt") or fact.get("source_section"),
                calculation=fact.get("calculation"),
                components=fact.get("components"),
                derivation=fact.get("derivation"),
                published=fact.get("source", {}).get("available_at"),
            )
        )
    if any(r["issue"] for r in rows):
        return dict(outcome="unknown", rows=rows, mean=None)
    mean = sum(r["value"] for r in rows) / len(rows)
    winner = next(
        (k for k in ("claim", "alternative") if abs(mean - selected[k]) <= selected["tolerance"] + 1e-13), "neither"
    )
    return dict(outcome=winner, mean=mean, rows=rows)


def _assess(store, idea, d):
    plan = _read(store, idea, d.plan, SCHEMA)
    if plan["input"]["action"] != "plan" or plan["result"]["status"] != "planned":
        raise ValueError("select a frozen, discriminating plan")
    if plan["input"].get("case_ref"):
        if d.observations or d.as_of:
            raise ValueError("use the existing thesis review for a case-based plan")
        review = _read(store, idea, d.review, REVIEW)["input"]
        if review["case_ref"] != plan["input"]["case_ref"]:
            raise ValueError("select a frozen, discriminating plan and review of the same thesis")
        case = Case.model_validate(_read(store, idea, review["case_ref"], CASE)["input"])
    else:
        if d.review or not d.observations or not d.as_of:
            raise ValueError("for a research-only plan supply observations revision IDs and as_of, without review")
        case = _baseline(store, idea, plan["input"]["baseline"])
        review = dict(case_ref="", observations=d.observations, as_of=d.as_of)
    if instant(review["as_of"]) < instant(case.as_of) or instant(review["as_of"]) > datetime.now(UTC):
        raise ValueError("choose an assessment cutoff after the plan baseline and before now")
    cutoff = instant(review["as_of"])
    selected = plan["result"]["selected"]
    incoming = _observations(store, idea, case, review["observations"], cutoff, selected,
                             derive_quarter=d.derive_quarter)
    measured = _measure(case, incoming, selected, cutoff)
    original = _facts_at(store, idea, case)
    dependencies = []
    for dep in plan["result"]["dependencies"]:
        key = tuple(dep["key"])
        old = original[key]
        new = incoming.get(key)
        updates = [
            v["revision"]
            for k, v in incoming.items()
            if k[:2] == key[:2]
            and k[4] == key[4]
            and k[3] > key[3]
            and not v["issue"]
            and v["definition"] == old["definition"]
        ]
        status = "preserved"
        correction = None
        if new and new["issue"] != "not_visible":
            correction = _difference(old, new)
            if correction["issue"]:
                status = "unknown"
            elif correction["delta"] or old["source"].get("excerpt") != new["source"].get("excerpt"):
                status = "review"
        dependencies.append(dict(**dep, status=status, correction=correction, new_period=sorted(set(updates))))
    saved_at = instant(store.get_revision(d.plan).created_at)
    prospect = all(r["published"] and instant(r["published"]) > saved_at for r in measured["rows"])
    return dict(
        **measured,
        dependencies=dependencies,
        as_of=review["as_of"],
        selected=selected,
        case_ref=review["case_ref"],
        baseline=case.model_dump() if not review["case_ref"] else None,
        observations=review["observations"],
        derive_quarter=d.derive_quarter,
        used=plan["result"]["used"] + [selected["key"]],
        historical=not prospect or (isinstance(case, Baseline) and case.reconstruction),
        planned_at=saved_at.isoformat(),
        affected=[r["statement"] for r in dependencies if r["status"] != "preserved"],
    )


def _scenario(store, idea, d):
    assessed = _read(store, idea, d.assessment, SCHEMA)
    if assessed["input"]["action"] != "evaluate":
        raise ValueError("select an assessed contrast")
    outcome = assessed["result"]
    if not outcome.get("case_ref"):
        return _research_scenario(store, idea, d, assessed)
    doc = _read(store, idea, assessed["input"]["review"], REVIEW)
    case = Case.model_validate(_read(store, idea, outcome["case_ref"], CASE)["input"])
    if d.kind == "scope":
        if d.field != "scope" or not isinstance(d.value, str) or d.value == outcome["selected"]["scope"]:
            raise ValueError("select a different reporting scope")
        cutoff = instant(outcome["as_of"])
        incoming = _rows(_facts(store, idea, doc["input"]["observations"]), case.instrument, cutoff)
        measured = _measure(case, incoming, dict(outcome["selected"], scope=d.value), cutoff)
        return dict(
            **measured,
            prior=outcome["outcome"],
            prior_mean=outcome["mean"],
            simulated=True,
            before=outcome["selected"]["scope"],
            after=d.value,
            limitation="scope_only",
        )
    if isinstance(d.value, str) or not case.scenarios or doc["alignment"]["gaps"] or doc["valuation"]["gaps"]:
        raise ValueError("use a numeric change on a fully mapped, valued review")
    opening = doc["alignment"]["opening"].copy()
    base = case.model_copy(deep=True)
    base.inverse = None
    if d.kind == "fact":
        if d.field not in case.mapped:
            raise ValueError("change one mapped opening fact in the thesis scale")
        before = opening[d.field]
        opening[d.field] = d.value
    else:
        if d.field != case.driver:
            raise ValueError("change only the first forecast year of the selected driver")
        before = base.scenarios[0].values[0]
        base.scenarios[0].values[0] = d.value
        _check(base, idea)
    if before == d.value:
        raise ValueError("choose a different input")
    value = calculate(base, opening, previous=(case, doc["alignment"]["opening"]))
    if value["gaps"] or value.get("version") != doc["valuation"].get("version"):
        return dict(simulated=True, status="unknown", gaps=value["gaps"] or ["model_version"])
    bridge = value["impact"]
    if bridge["baseline_per_share"] != doc["valuation"]["scenarios"][0]["per_share"]:
        raise ValueError("review valuation no longer reproduces")
    return dict(
        simulated=True,
        before=before,
        after=d.value,
        scale=case.scale,
        currency=case.currency,
        per_share=value["scenarios"][0]["per_share"],
        **bridge,
        limitation="fixed_other_inputs",
    )


def _research_scenario(store, idea, d, assessed):
    outcome = assessed["result"]
    case = _baseline(store, idea, outcome["baseline"])
    cutoff = instant(outcome["as_of"])
    selected = dict(outcome["selected"])
    if d.kind == "scope":
        if d.field != "scope" or not isinstance(d.value, str) or d.value == selected["scope"]:
            raise ValueError("select a different reporting scope")
        before = selected["scope"]
        selected["scope"] = d.value
    changed = _observations(store, idea, case, outcome["observations"], cutoff, selected,
                            derive_quarter=outcome.get("derive_quarter", False))
    if d.kind == "assumption":
        if d.field != selected["metric"] or isinstance(d.value, str):
            raise ValueError("change the selected prediction metric as a ratio")
        before = selected["claim"]
        selected["claim"] = d.value
        if not (-1 < d.value <= 10 if d.field == "revenue_growth" else 0 <= d.value <= 1):
            raise ValueError("enter predictions as ratios")
        if abs(selected["claim"] - selected["alternative"]) <= 2 * selected["tolerance"]:
            return dict(simulated=True, status="unknown", outcome="unknown", before=before, after=d.value,
                        gaps=["overlapping_predictions"], limitation="research_only_no_valuation")
    elif d.kind == "fact":
        candidates = [k for k,f in changed.items() if k[0] == d.field and k[4] == selected["scope"]
                      and not f["issue"] and k[3] in {w.end for w in case.window}]
        if d.field != selected["metric"] or isinstance(d.value, str) or len(candidates) != 1:
            return dict(simulated=True, status="unknown", outcome="unknown", gaps=["no_unique_fact_mapping"],
                        limitation="research_only_no_valuation")
        key = candidates[0]
        before = changed[key]["normalized"]
        changed[key]["normalized"] = d.value
        changed[key].pop("calculation", None)
        changed[key].pop("components", None)
        changed[key].pop("derivation", None)
    if before == d.value:
        raise ValueError("choose a different input")
    measured = _measure(case, changed, selected, cutoff)
    return dict(**measured, simulated=True, before=before, after=d.value, prior=outcome["outcome"],
                prior_mean=outcome["mean"], limitation="research_only_no_valuation", gaps=["no_valuation_model"])


def run(store, idea, data):
    """Dispatch one immutable step. Scenarios cannot be cited as new facts."""
    if idea.kind != "hypothesis":
        raise ValueError("select a company hypothesis")
    model = {"plan": Plan, "evaluate": Assess, "scenario": Scenario}.get(data.get("action"))
    if not model:
        raise ValueError("choose plan, evaluate or scenario")
    if model is Scenario and not str(data.get("assessment", "")).startswith("note_"):
        raise ValueError("assessment must be the note_…_rN revision ID returned by evaluate, not a description. "
                         "For a research-only assessment set field to its selected metric key, value to a "
                         "decimal ratio, or field=scope and value to the new scope. Put explanation in rationale.")
    step = model.model_validate(data)
    if isinstance(step, Plan):
        return _plan(store, idea, step)
    if isinstance(step, Assess):
        return _assess(store, idea, step)
    return _scenario(store, idea, step)
