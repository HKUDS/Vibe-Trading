"""Bounded candidate search with an immutable validation trail and one final holdout."""

import json
import math
from datetime import date

from pydantic import Field
from src.factors.incremental import _IndexRoster, roster_at_signal

from .thesis_case import _Model, Text, _ref
from .expressions import Formula, materialize, similarity
from .trained import fit, estimate, digest


class Ancestor(_Model):
    project: Text
    idea: Text
    revision: Text
    round: int = Field(ge=1)


class Search(_Model):
    formulas: list[Formula] = Field(default_factory=list, max_length=24,
        description="Bounded expressions. For rank(close), use field=close,operator=rank,window=1,scale=1.")
    ancestor: Ancestor | None = None
    source: Text
    base: list[Text] = Field(min_length=1, max_length=8,
        description="Registered factor IDs or declared local:formulaN baseline. A formula string is not an ID.")
    candidates: list[Text] = Field(default_factory=list, max_length=24,
        description="Named registry IDs such as alpha101_101. Omit for a formula-only search.")
    budget: int = Field(ge=1, le=12)
    train_bars: int = Field(ge=3)
    holdout_bars: int = Field(ge=1)
    cost_bps: float = Field(ge=0, lt=10000)
    bars: list[dict] = Field(min_length=8, max_length=500)
    membership: list[_IndexRoster] = Field(default_factory=list,
        description="Effective dated rosters {day,known_on,members}, not individual symbol/member records. "
                    "For saved historical panels use the panel alternative; retain unknown member states.")
    paper: dict | None = None
    theme: Text | None = None


def measurement_scope(base):
    """Describe the existing compare_increment result, without recalculating a score."""
    return dict(
        baseline=list(base), comparison="base plus candidate minus the same fixed base",
        score="delta.total_return = added.total_return - original.total_return",
        return_unit="decimal return difference; 0.01 is one percentage point",
        holding="prior-session ranks; next open to close; long top-ranked basket, flat overnight",
        costs="cost_bps on both entry and exit",
        independent="no inherited holdout overlap; not a standalone factor return or validation award",
        parent="prior feedback round; null does not remove the fixed baseline",
        standalone="not stored as attempt.score; paper.strict/alternative may separately contain it",
        zero_delta="no marginal change in this comparison, not zero standalone predictive power",
        deduplication="saved attempt status/similarity only; no certificate of whole-library uniqueness",
    )


def _freeze_coverage(result, sources):
    """Share identical authenticated coverage rows across feedback attempts."""
    catalog = {}

    def freeze(attempt):
        item = dict(attempt)
        rows = item.pop("coverage", None)
        refs = item.get("coverage_refs", []) if rows is None else [digest(row) for row in rows]
        if rows is not None:
            sources.update(zip(refs, rows, strict=True))
        if refs:
            for ref in refs:
                row = sources.get(ref)
                if row is None or digest(row) != ref:
                    raise ValueError("saved factor coverage changed or unavailable")
                catalog[ref] = row
            item["coverage_refs"] = refs
        return item

    result = dict(result, attempts=[freeze(a) for a in result["attempts"]])
    if isinstance(result.get("holdout"), dict):
        result["holdout"] = freeze(result["holdout"])
    if catalog:
        result["coverage_catalog"] = catalog
    return result


def _model_score(bars, days, train, features, penalty, membership=(), formulas=None):
    """Fit on prior-close features and next-session open-to-close outcomes."""
    panel = {(b["symbol"], b["day"]): b for b in bars}
    if not membership:
        # Preserve the existing non-historical research contract and summation
        # order. Its comparison remains explicitly biased without a roster.
        x, y = [], []
        for a, b in zip(days[: train - 1], days[1:train]):
            for symbol, day in panel:
                if day == a and (symbol, b) in panel:
                    row = panel[symbol, b]
                    x.append([panel[symbol, a][key] for key in features])
                    y.append(row["close"] / row["open"] - 1)
        params = fit(x, y, penalty)
        return [dict(row, **{"local:ridge": estimate(params, [row[key] for key in features])})
                for row in bars], params
    import pandas as pd

    symbols = sorted({b["symbol"] for b in bars})
    rosters = sorted((_IndexRoster.model_validate(row) for row in membership), key=lambda row: row.day)

    def vectors(prior, today):
        members, unknown, _ = roster_at_signal(rosters, today, date.fromisoformat(prior), symbols)
        if unknown or rosters and any((symbol, prior) not in panel for symbol in members):
            return {}
        members = [symbol for symbol in members if (symbol, prior) in panel]
        values = {symbol: [] for symbol in members}
        for key in features:
            formula = (formulas or {}).get(key)
            if formula is not None and formula.operator == "rank":
                ranks = pd.Series({symbol: panel[symbol, prior][formula.field] for symbol in members}).rank(pct=True)
                column = {symbol: float(ranks[symbol] * formula.scale) for symbol in members}
            else:
                column = {symbol: panel[symbol, prior][key] for symbol in members}
            for symbol in members:
                values[symbol].append(column[symbol])
        return {symbol: value for symbol, value in values.items() if all(math.isfinite(v) for v in value)}

    x, y = [], []
    for a, b in zip(days[: train - 1], days[1:train]):
        for symbol, values in vectors(a, b).items():
            if (symbol, b) in panel:
                row = panel[symbol, b]
                x.append(values)
                y.append(row["close"] / row["open"] - 1)
    if rosters and not x:
        raise ValueError("missing_training_membership")
    params = fit(x, y, penalty)
    predictions = {(symbol, a): estimate(params, values)
                   for a, b in zip(days, days[1:]) for symbol, values in vectors(a, b).items()}
    return [dict(row, **{"local:ridge": predictions.get((row["symbol"], row["day"]), float("nan"))})
            for row in bars], params


def run(store, idea, data):
    """Resume only the current head. Final scoring cannot supply future feedback."""
    from src.factors.incremental import compare_increment
    from src.factors.registry import get_default_registry
    from src.research_lab.studies import fold_boundaries
    from .store import idea_definition_sha256

    schema = "factor-search/v1"
    if idea.kind not in ("factor", "strategy") or idea.disabled_at:
        raise ValueError("select active strategy or factor")

    def parse(value):
        if "panel" not in value:
            return Search.model_validate(value)
        from .panel import adapt

        full = adapt(store, idea, value, "search")
        bars = full.pop("bars")
        entry = Search.model_validate(dict(full, bars=bars[:8]))
        entry.bars = bars
        return entry

    previous = data.get("resume")
    attempts = []
    coverage_sources = {}
    if previous:
        if set(data) - {"resume", "budget", "finalize"}:
            raise ValueError("frozen_plan")
        prior = json.loads(_ref(store, idea, previous, schema).content)["result"]
        first = prior["first"] or previous
        original = json.loads(_ref(store, idea, first, schema).content)["input"]
        d = parse(original)
        attempts = prior["attempts"]
        coverage_sources.update(prior.get("coverage_catalog", {}))
        budget = data.get("budget", d.budget)
    else:
        first = None
        d = parse(data)
        budget = d.budget
    generated = {"local:formula" + str(i): f for i, f in enumerate(d.formulas)}
    formula_candidates = [name for name in generated if name not in d.base]
    if not formula_candidates and not d.candidates:
        raise ValueError("choose at least one formula or named candidate")
    if set(generated) & set(d.candidates):
        raise ValueError("reserved formula name")
    d.candidates = formula_candidates + d.candidates
    if d.theme:
        if d.membership:
            raise ValueError("choose theme or membership")
        d.membership = [_IndexRoster.model_validate(row) for row in
                        json.loads(_ref(store, idea, d.theme, "theme/v1").content)["result"]["history"]]
    final = data.get("finalize", False)
    if type(final) is not bool or type(budget) is not int or not 1 <= budget <= 12 or len(attempts) >= 48 and not final:
        raise ValueError("invalid_budget")
    days = sorted({r["day"] for r in d.bars})
    for day in days:
        date.fromisoformat(day)
    if any("local:ridge" in r for r in d.bars):
        raise ValueError("reserved_feature")
    stop, _ = fold_boundaries(len(days), d.train_bars, 1, d.holdout_bars)
    test_start = days[stop]
    registry = get_default_registry()
    registered = set(registry.list())
    if len(set(d.base)) != len(d.base):
        raise ValueError("choose unique fixed baseline IDs")
    development = [r for r in d.bars if r["day"] < test_start]
    for key in d.base:
        if key in generated:
            try:
                values = materialize(generated[key], development, key)
                if not any(math.isfinite(r[key]) for r in values):
                    raise ValueError("no finite development values")
            except (KeyError, ValueError, TypeError) as exc:
                raise ValueError(f"Fixed baseline {key} cannot be computed before the reserved holdout: {exc}. "
                                 "Check the declared field and lookback; do not borrow held-out rows.") from exc
        elif key not in registered and not (key.startswith("local:") and any(key in r for r in development)):
            raise ValueError(f"Unknown fixed baseline {key}. Use a registered ID, or declare "
                             "formulas=[{field:close,operator:rank,window:1,scale:1}] and base=[local:formula0]. "
                             "Do not put rank(close) or Python in an ID. No search was frozen.")
    panel = digest(sorted((r["day"], r["symbol"], r["open"], r["close"]) for r in d.bars if r["day"] >= test_start))
    identity = idea_definition_sha256(idea)
    for note in store.list_notes(idea.project_id):
        if note.schema != schema:
            continue
        result = json.loads(note.content)["result"]
        if result["panel"] != panel:
            continue
        if result["status"] == "sealed" or (not previous or result.get("resume") == previous):
            raise ValueError("holdout_used_or_stale_head")
    if previous and prior["definition"] != identity:
        raise ValueError("version_changed")
    from backtest.strategy_replay import runtime_identity

    operators = {
        k: digest(registry.get_source(k)) if k in registry.list() else "local" if k.startswith("local:") else "missing"
        for k in (*d.base, *d.candidates)
    }
    if d.membership:
        # Historical scores computed with a different roster clock are not
        # interchangeable with the corrected signal-close comparison.
        operators["membership_clock"] = "signal_close_v3"
    frozen = d.model_dump(exclude={"budget", "ancestor"} if generated else {"budget", "ancestor", "formulas"})
    frozen["membership"] = [row.model_dump(exclude_unset=True) for row in d.membership]
    context = digest(
        [
            frozen,
            operators,
            runtime_identity(),
            identity,
        ]
    )
    lineage = []
    inherited = None
    independent = True
    if d.ancestor:
        ancestor = d.ancestor
        owner = store.get_idea(ancestor.idea)
        if (
            not owner
            or owner.disabled_at
            or owner.project_id != ancestor.project
            or owner.project_id == idea.project_id
        ):
            raise ValueError("choose an active source strategy in a different project")
        foreign = json.loads(_ref(store, owner, ancestor.revision, schema).content)["result"]
        if foreign["definition"] != idea_definition_sha256(owner) or len(foreign["attempts"]) < ancestor.round:
            raise ValueError("source definition or attempt changed")
        attempt = foreign["attempts"][ancestor.round - 1]
        coverage_sources.update(foreign.get("coverage_catalog", {}))
        if attempt["spec"]["candidate"] != d.candidates[0] or "features" in attempt["spec"]:
            raise ValueError("select a named factor as the first candidate")
        lineage = [
            *foreign.get("lineage", []),
            dict(
                **ancestor.model_dump(),
                status=attempt["status"],
                reason=attempt.get("reason"),
                expression=attempt["expression"],
                context=foreign.get("context"),
                panel=foreign["panel"],
                holdout_start=foreign["holdout_start"],
                holdout_days=foreign.get("holdout_days"),
            ),
        ]
        if len(lineage) > 20:
            raise ValueError("too many ancestors")
        independent = all(
            a["panel"] != panel and a["holdout_days"] and not set(a["holdout_days"]).intersection(days[stop:])
            for a in lineage
        )
        if foreign.get("context") == context and attempt["status"] != "duplicate":
            inherited = attempt
    if previous and (prior.get("context", context) != context or prior.get("lineage", []) != lineage):
        raise ValueError("search data or operator changed")

    def evaluate(spec, holdout=False):
        rows = d.bars if holdout else [r for r in d.bars if r["day"] < test_start]
        for key in d.base:
            if key in generated:
                rows = materialize(generated[key], rows, key)
        params = None
        if "features" in spec:
            rows, params = _model_score(rows, days, d.train_bars, spec["features"], spec["penalty"],
                                        d.membership, generated)
        key = spec["candidate"]
        proof = None
        if key in generated:
            formula = generated[key]
            proof = digest(formula.model_dump())
            rows = materialize(formula, rows, key)
        if key in registry.list():
            proof = digest(registry.get_source(key))
        idx = stop if holdout else d.train_bars
        request = dict(
            bars=rows,
            universe="local",
            membership=d.membership,
            base=d.base,
            candidate=key,
            cost_bps=d.cost_bps,
            locked_through=days[idx - 1],
            test_start=days[idx],
            test_end=days[-1] if holdout else days[stop - 1],
        )
        if key == d.candidates[0] and d.paper:
            request["paper"] = d.paper
        value = compare_increment(request)
        status = "duplicate" if value.get("duplicate") else value["status"]
        return dict(
            status=status,
            reason=value.get("reason"),
            delta=value.get("delta"),
            coverage=value.get("coverage", []),
            biased=value.get("biased"),
            paper=value.get("paper"),
            params=params,
            formula=proof,
            score=value["delta"]["total_return"] if status == "measured" else None,
        )

    def best():
        return max((a for a in attempts if a.get("score") is not None), key=lambda a: a["score"], default=None)

    result = dict(
        first=first,
        resume=previous,
        definition=identity,
        panel=panel,
        holdout_start=test_start,
        holdout_days=days[stop:],
        attempts=attempts,
        context=context,
        operators=operators,
        lineage=lineage,
        independent=independent,
        measurement=measurement_scope(d.base),
        evaluation=dict(attempt_scores="development_validation", training_through=days[d.train_bars-1],
                        validation_start=days[d.train_bars], validation_end=days[stop-1],
                        holdout_start=test_start, holdout_end=days[-1]),
    )
    if final:
        if not independent:
            raise ValueError("reserve an independent holdout before deriving")
        selected = best()
        if not selected:
            raise ValueError("no_valid_candidate")
        score = evaluate(selected["spec"], True)
        if (score["formula"], score["params"]) != (selected["formula"], selected["params"]):
            raise ValueError("version_changed")
        return _freeze_coverage(dict(**result, status="sealed", selected=selected["spec"], holdout=score),
                                coverage_sources)
    result["prior_attempts"] = len(attempts)
    seen = {a["expression"] for a in attempts}
    for _ in range(min(budget, 48 - len(attempts))):
        i = len(attempts)
        leader = best()
        if i < len(d.candidates):
            spec = dict(candidate=d.candidates[i])
            if d.candidates[i] in generated:
                spec["formula"] = generated[d.candidates[i]].model_dump()
        else:
            # Restrict learned candidates to known columns. Validation feedback
            # chooses a feature and regularization direction, never test labels.
            features = [k for k in d.base if k.startswith("local:")]
            extra = leader and leader["spec"]["candidate"]
            if (
                extra
                and extra.startswith("local:")
                and extra != "local:ridge"
                and extra not in generated
                and extra not in features
            ):
                features.append(extra)
            if not features:
                features = ["close"]
            n = i - len(d.candidates)
            spec = dict(
                candidate="local:ridge",
                features=features,
                penalty=10.0 ** (min(n, 8) * (1 if leader and leader["score"] > 0 else -1)),
            )
        fingerprint = digest(spec)
        attempt = dict(round=i + 1, spec=spec, expression=fingerprint, parent=leader and leader["round"])
        nearby = []
        if "formula" in spec:
            prior_specs = {
                digest(a["spec"]["formula"]): a["spec"]["formula"] for a in attempts if "formula" in a["spec"]
            }
            if d.ancestor and (parent_formula := foreign["attempts"][d.ancestor.round - 1]["spec"].get("formula")):
                prior_specs[digest(parent_formula)] = parent_formula
            for saved in store.list_notes(idea.project_id):
                if saved.schema != schema:
                    continue
                for item in json.loads(saved.content)["result"]["attempts"]:
                    candidate = item["spec"].get("formula")
                    if candidate:
                        prior_specs[digest(candidate)] = candidate
            nearby = similarity(
                generated[spec["candidate"]], prior_specs.values(), [r for r in d.bars if r["day"] < test_start]
            )
            attempt["similar"] = nearby[:12]
        if inherited and i == 0 and inherited["expression"] == fingerprint:
            attempt = dict(inherited, round=1, parent=None, reused=True)
        elif any(v["same"] for v in nearby):
            attempt.update(status="duplicate")
        elif fingerprint in seen or spec["candidate"] in d.base:
            attempt.update(status="duplicate")
        else:
            try:
                attempt.update(evaluate(spec))
            except (KeyError, ValueError, ArithmeticError, TypeError, IndexError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else type(exc).__name__
                attempt.update(status="failed", reason=reason)
        attempts.append(attempt)
        seen.add(fingerprint)
    return _freeze_coverage(dict(**result, status="budget_exhausted", selected=best() and best()["spec"]),
                            coverage_sources)
