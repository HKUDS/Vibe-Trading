"""Align disclosed facts, then evaluate predeclared operating tests independently."""

from datetime import date, datetime
from decimal import Decimal
import operator

from .financial_facts import decode_financial_facts

SCALES = {
    "units": 1,
    "unit": 1,
    "万元": 10000,
    "亿元": 100000000,
    "thousand": 1000,
    "thousands": 1000,
    "million": 10**6,
    "millions": 10**6,
    "billion": 10**9,
    "billions": 10**9,
}
_RATIOS = {"%": 100, "percent": 100, "percentage": 100, "ratio": 1, "bps": 10000}


def instant(value):
    """Parse one unambiguous disclosure instant.

    Args:
        value: ISO timestamp with offset.

    Returns:
        Aware datetime.

    Raises:
        ValueError: Missing timezone or malformed input.
    """
    if not isinstance(value, str) or (stamp := datetime.fromisoformat(value)).tzinfo is None:
        raise ValueError("ISO timestamp with offset required")
    return stamp


def _key(row):
    return (
        row["metric"],
        row["period_kind"],
        row.get("period_start", ""),
        row.get("period_end") or row.get("as_of_date"),
        row["scope"],
    )


def _normalize(f):
    unit = (f["unit"] or "").lower()
    value = Decimal(str(f["value"]))
    if not f["currency"]:
        if unit in _RATIOS:
            return "ratio", value / _RATIOS[unit]
        if unit in ("shares", "thousand shares", "million shares"):
            return "shares", value * {"shares": 1, "thousand shares": 1000, "million shares": 10**6}[unit]
    elif unit in SCALES or unit == f["currency"].lower():
        return "money", value * SCALES.get(unit, 1)
    raise ValueError("unit")


def _rows(revisions, instrument, cutoff, *, include_preliminary=False, reconstruction=False):
    result = {}
    for revision in revisions:
        doc = decode_financial_facts(revision.content)
        if doc["subject"] != instrument:
            raise ValueError("filing issuer mismatch")
        sources = {s["id"]: s for s in doc["sources"]}
        for raw in doc["facts"]:
            source = sources.get(raw["source_id"], {})
            fact = dict(raw, revision=revision.revision_id, source=source, issue=None)
            key = _key(fact)
            try:
                disclosed, fetched = (instant(source.get(k)) for k in ("available_at", "retrieved_at"))
                stage = raw.get("stage", "final")
                if (not reconstruction and fetched > cutoff) or disclosed > cutoff:
                    fact = dict(metric=key[0], revision=revision.revision_id, issue="not_visible")
                elif disclosed > fetched or (stage == "final" and disclosed.date() < date.fromisoformat(key[3])):
                    fact["issue"] = "chronology"
                elif stage != "final" and not include_preliminary:
                    fact["issue"] = "preliminary"
                elif (
                    stage in ("forecast", "amendment")
                    and raw.get("range") is not None
                    and source.get("method")
                    and raw["verification_status"] == "partial"
                ):
                    bounds = raw["range"]
                    if (
                        raw["value"] is not None
                        or not isinstance(bounds, list)
                        or len(bounds) != 2
                        or any(type(v) not in (float, int) for v in bounds)
                        or bounds[0] > bounds[1]
                    ):
                        raise ValueError("invalid range")
                    dimension, low = _normalize(dict(raw, value=bounds[0]))
                    high = _normalize(dict(raw, value=bounds[1]))[1]
                    fact.update(dimension=dimension, normalized_range=[float(low), float(high)])
                elif raw["verification_status"] != "verified" or not source.get("method"):
                    fact["issue"] = "unverified"
                else:
                    try:
                        dimension, number = _normalize(fact)
                        if not abs(number) < Decimal("1e308"):
                            raise ValueError
                        fact.update(dimension=dimension, normalized=float(number))
                    except ValueError:
                        fact["issue"] = "unit"
            except ValueError as error:
                if str(error) == "invalid range":
                    raise
                fact["issue"] = "unit" if str(error) == "unit" else "timestamp"
                disclosed = None
            prior = result.get(key)
            if prior:
                if fact["issue"] in ("not_visible", "preliminary") and prior["issue"] not in (
                    "not_visible",
                    "preliminary",
                ):
                    continue
                if disclosed and prior["issue"] not in ("timestamp", "not_visible", "preliminary"):
                    earlier = instant(prior["source"]["available_at"])
                    if earlier > disclosed:
                        continue
                    if earlier == disclosed:
                        fact["issue"] = "ambiguous"
                elif prior["issue"] == "timestamp":
                    fact["issue"] = "timestamp"
            result[key] = fact
    return result


def _difference(old, new):
    issue = new["issue"] or (old and old["issue"])
    if old and not issue:
        issue = next((k for k in ("scope", "definition", "currency", "dimension") if old[k] != new[k]), None)
        if not issue and instant(old["source"]["available_at"]) > instant(new["source"]["available_at"]):
            issue = "older_disclosure"
    delta = None
    if old and not issue:
        delta = float(_normalize(new)[1] - _normalize(old)[1])
    return dict(old=old, new=new, issue=issue, delta=delta)


def align(case, originals, observations, cutoff):
    """Reconcile one immutable opening with new disclosures in canonical units.

    Args:
        case: Thesis inputs defining model scale and fact mapping.
        originals: Original financial revisions.
        observations: New financial revisions.
        cutoff: Last visible instant.

    Returns:
        Restatements, cross-period changes, rule outcome and mapped opening.
    """
    original = _rows(originals, case.instrument, instant(case.as_of))
    incoming = _rows(observations, case.instrument, cutoff)
    combined = {**original, **incoming}
    changes = []
    gaps = []
    opening = case.opening.copy()
    for key, new in sorted(incoming.items()):
        old = original.get(key)
        if old:
            changes.append(dict(kind="restatement", **_difference(old, new)))
            continue
        prior = [k for k in combined if k[:2] == key[:2] and k[3] < (key[2] or key[3]) and k[4] == key[4]]
        before = combined[max(prior, key=lambda k: k[3])] if prior else None
        row = _difference(before, new)
        if before and key[2] and not row["issue"]:

            def span(item):
                return (date.fromisoformat(item["period_end"]) - date.fromisoformat(item["period_start"])).days

            if abs(span(before) - span(new)) > 7:
                row.update(issue="duration", delta=None)
        changes.append(dict(kind="period" if before else "new", **row))
    for field in case.mapped:
        keys = [
            k
            for k in original
            if k[0] == field
            and k[3] == case.valuation_date
            and k[4] == case.test.scope
            and k[1] == ("duration" if field == "revenue" else "instant")
        ]
        if len(keys) != 1:
            gaps.append(field + ": missing or ambiguous baseline")
            continue
        key = keys[0]
        old = original[key]
        candidates = [k for k in incoming if k[0] == field and k[3] == key[3]]
        if key not in incoming and candidates:
            gaps.append(field + ": scope or period mismatch")
            continue
        new = combined[key]
        issue = _difference(old, new)["issue"]
        if issue or old["currency"] != case.currency or old.get("dimension") != "money":
            gaps.append(field + ": " + (issue or "currency"))
        elif opening.get(field) != old["normalized"] / SCALES[case.scale]:
            gaps.append(field + ": snapshot mismatch")
        else:
            opening[field] = new["normalized"] / SCALES[case.scale]
    return dict(changes=changes, opening=opening, gaps=gaps, test=_test(case, incoming, cutoff))


def _test(case, incoming, cutoff):
    rule = case.test
    observations = []
    for window in rule.window:
        candidates = {k: f for k, f in incoming.items() if k[0] == rule.metric and k[3] == window.end}
        row = candidates.get((rule.metric, "duration", window.start, window.end, rule.scope))
        issue = "missing"
        if row:
            issue = row["issue"]
            if not issue and (
                row["definition"] != rule.definition
                or row.get("dimension") != "ratio"
                or not 0 <= row["normalized"] <= 1
            ):
                issue = "incompatible"
            if not issue and instant(row["source"]["available_at"]) <= instant(case.as_of):
                issue = "already_known"
        elif candidates:
            issue = "incompatible"
        if issue and cutoff < instant(window.due):
            issue = "pending"
        observations.append(dict(period=window.end, issue=issue, fact=row))
    issues = {o["issue"] for o in observations} - {None}
    if issues:
        outcome = "pending" if issues == {"pending"} else "unknown"
    else:
        hits = [getattr(operator, rule.op)(o["fact"]["normalized"], rule.value) for o in observations]
        matched = any(all(hits[i : i + rule.consecutive]) for i in range(len(hits) - rule.consecutive + 1))
        outcome = (
            ("triggered" if matched else "not_triggered") if rule.mode == "alert" else ("met" if matched else "failed")
        )
    return dict(outcome=outcome, observations=observations)
