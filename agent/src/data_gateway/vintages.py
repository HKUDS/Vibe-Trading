"""Portable macro observations with explicit release-time precision."""

from datetime import date, datetime, timezone
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.projects.thesis_review import instant


def replay(payload):
    """Select last published vintage per observation at a timezone-aware cutoff.

    Args:
        payload: Local rows, source rights, field map, zone and cutoff.

    Returns:
        Vintage history through cutoff, selected values and coverage gaps.

    Raises:
        ValueError: Missing provenance, duplicates or malformed dates.
    """
    at = instant(payload["as_of"])
    try:
        zone = ZoneInfo(payload["zone"])
    except ZoneInfoNotFoundError as exc:
        raise ValueError("unknown release timezone") from exc
    for key in ("series", "source", "license", "unit", "definition"):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise ValueError("missing " + key)
    fields = payload.get("fields", {})
    selected, history, gaps, seen = {}, [], [], set()
    if not isinstance(payload["rows"], list) or not payload["rows"]:
        raise ValueError("supply observation rows")
    for index, raw in enumerate(payload["rows"]):
        row = {k: raw.get(fields.get(k, k)) for k in ("period", "published", "retrieved", "vintage", "value")}
        period, published = row["period"], row["published"]
        if not published or not row["retrieved"] or not row["vintage"]:
            gaps.append(dict(row=index, reason="unknown_release"))
            continue
        date.fromisoformat(period)
        day_only = len(published) == 10
        release = (
            datetime.combine(date.fromisoformat(published), datetime.min.time(), zone)
            if day_only
            else instant(published)
        )
        fetched = instant(row["retrieved"])
        if fetched < release or fetched > datetime.now(timezone.utc):
            raise ValueError("invalid retrieval chronology")
        if day_only and at.astimezone(zone).date() == release.date():
            gaps.append(dict(row=index, reason="intraday_unknown"))
            selected[period] = (at, None)
            continue
        if release > at:
            continue
        if (period, release) in seen:
            raise ValueError("ambiguous release")
        seen.add((period, release))
        if row["value"] in (None, "", "."):
            gaps.append(dict(row=index, reason="missing_value"))
            row["value"] = None
        elif isinstance(row["value"], bool) or not math.isfinite(float(row["value"])):
            raise ValueError("non-finite observation")
        else:
            row["value"] = float(row["value"])
        history.append(row)
        if period not in selected or selected[period][0] < release:
            selected[period] = (release, row)
    return dict(
        selected=[r for _, r in sorted(selected.values(), key=lambda x: x[0]) if r and r["value"] is not None],
        history=history,
        gaps=gaps,
        fallback=payload.get("fallback"),
    )
