"""Align disclosed facts, then evaluate predeclared operating tests independently."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import operator

from .financial_facts import decode_financial_facts

SCALES = {
    "units": 1,
    "unit": 1,
    "元": 1,
    "千元": 1000,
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


def _money_scale(unit, currency):
    """Read a monetary scale with an optional matching ISO currency label."""
    name = " ".join((unit or "").lower().split())
    code = (currency or "").lower()
    if name == code and code:
        return 1
    if code and name.startswith(code + " "):
        name = name[len(code) + 1:]
    elif code and name.endswith(" " + code):
        name = name[:-len(code) - 1]
    return SCALES.get(name)


def _normalize(f):
    unit = (f["unit"] or "").lower()
    value = Decimal(str(f["value"]))
    if not f["currency"]:
        if unit in _RATIOS:
            return "ratio", value / _RATIOS[unit]
        if unit in ("shares", "thousand shares", "million shares"):
            return "shares", value * {"shares": 1, "thousand shares": 1000, "million shares": 10**6}[unit]
    elif f["currency"] == "CNY" and unit in ("thousands_yuan", "ten_thousands_yuan"):
        return "money", value * (1000 if unit == "thousands_yuan" else 10000)
    elif (scale := _money_scale(unit, f["currency"])) is not None:
        return "money", value * scale
    raise ValueError("unit")


def disclosure_bound(source, instrument):
    """Use an exact release, or a date with an explicitly identified source zone.

    This comparison-only boundary is never stored as a source timestamp.
    """
    if source.get("available_at") is not None:
        return instant(source["available_at"])
    symbol, _, market = instrument.partition(".")
    raw = source.get("available_date")
    zone = source.get("zone")
    if not zone and market in {"SH", "SZ", "BJ"} and len(symbol) == 6 and symbol.isdigit():
        zone = "Asia/Shanghai"
    if (not zone or not isinstance(raw, str) or date.fromisoformat(raw).isoformat() != raw or raw == "9999-12-31"):
        raise ValueError("exact disclosure time required")
    try:
        zone = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, TypeError) as exc:
        raise ValueError("unknown source release timezone") from exc
    return datetime.combine(date.fromisoformat(raw) + timedelta(days=1), datetime.min.time(),
                            tzinfo=zone)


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
            for derived in ("normalized", "normalized_range", "comparison_range", "precision", "visible_from", "range_issue"):
                fact.pop(derived, None)
            key = _key(fact)
            try:
                fetched = instant(source.get("retrieved_at"))
                disclosed = disclosure_bound(source, instrument) if include_preliminary else instant(source.get("available_at"))
                publication_day = disclosed.date()
                if source.get("available_at") is None:
                    publication_day = date.fromisoformat(source["available_date"])
                    fact["precision"] = "date"
                    fact["visible_from"] = disclosed.isoformat()
                stage = raw.get("stage", "final")
                if (not reconstruction and fetched > cutoff) or disclosed > cutoff:
                    fact = dict(metric=key[0], revision=revision.revision_id, issue="not_visible")
                elif ((source.get("available_at") is not None and disclosed > fetched)
                      or (source.get("available_at") is None and publication_day > fetched.astimezone(disclosed.tzinfo).date())
                      or (stage == "final" and publication_day < date.fromisoformat(key[3]))):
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
                    earlier = disclosure_bound(prior["source"], instrument)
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
                or not (
                    -1 < row["normalized"] <= 10 if rule.metric == "revenue_growth" else 0 <= row["normalized"] <= 1
                )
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
