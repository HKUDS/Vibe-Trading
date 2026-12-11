"""Bounded previews of live research evidence for Desk models."""

import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from itertools import islice
from math import ceil, isfinite


_SERIES_LIMIT = 4
_FIELD_LIMIT = 8
_TEXT_LIMIT = 120
_DATE_FIELDS = ("date", "trade_date", "timestamp", "REPORT_DATE", "published", "observed_at", "as_of")
_DECIMAL_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _sample(value):
    if isinstance(value, Mapping):
        return {
            str(key)[:_TEXT_LIMIT]: _sample(item)
            for key, item in islice(
                ((key, item) for key, item in value.items() if not isinstance(item, (Mapping, list, tuple))),
                _FIELD_LIMIT,
            )
        }
    if isinstance(value, (list, tuple)):
        return [_sample(item) for item in value[:_FIELD_LIMIT] if not isinstance(item, (Mapping, list, tuple))]
    return value[:_TEXT_LIMIT] if isinstance(value, str) else value


def _series(value, path=(), depth=0):
    if isinstance(value, (list, tuple)):
        if value:
            first, last = value[0], value[-1]
            summary = {"rows": len(value), "first": _sample(first), "last": _sample(last)}
            for key in _DATE_FIELDS:
                if isinstance(first, Mapping) and isinstance(last, Mapping) and key in first and key in last:
                    summary["range"] = [_sample(first[key]), _sample(last[key])]
                    break
            yield {"path": list(path), **summary}
    elif isinstance(value, Mapping) and depth < 4:
        if "data" in value:
            yield from _series(value["data"], (*path, "data"), depth + 1)
        else:
            for key, item in value.items():
                yield from _series(item, (*path, str(key)[:_TEXT_LIMIT]), depth + 1)


def _result_summary(value):
    summary = {"preview": _sample(value)}
    if isinstance(value, Mapping):
        for container in (value, value.get("data")):
            if not isinstance(container, Mapping):
                continue
            for key in ("paging", "_paging", "pagination"):
                page = container.get(key)
                if isinstance(page, Mapping):
                    summary["paging"] = {
                        field: page[field] for field in ("total", "offset", "returned", "next_offset", "complete")
                        if field in page
                    }
                    break
    series = list(islice(_series(value), _SERIES_LIMIT))
    if series:
        summary["series"] = series
    elif isinstance(value, Mapping) and "data" in value:
        summary["data"] = _sample(value["data"])
    return summary


def _retry_after(value):
    if not isinstance(value, Mapping):
        return None
    delay = value.get("retry_after_seconds", value.get("retry_after"))
    return delay if type(delay) in (int, float) and isfinite(delay) and delay > 0 else None

# Names from the tool output contracts. Values in pagination and provenance
# describe delivery and never establish that a required observation exists.
_CONTAINERS = frozenset({"data", "rows", "periods", "series", "articles", "filings", "excerpts", "points", "calls", "puts"})
_METADATA = frozenset({
    "ok", "success", "status", "message", "error", "count", "total", "returned", "row_count", "truncated",
    "symbol", "ticker", "code", "market", "source", "currency", "unit", "interval", "period", "statement",
    "start", "end", "start_date", "end_date", "provenance", "pagination", "paging", "available_at",
    *_DATE_FIELDS,
})


def _finite_decimal(value):
    if type(value) in (int, float):
        return isfinite(value)
    if isinstance(value, str) and _DECIMAL_TEXT.fullmatch(value):
        try:
            return Decimal(value).is_finite()
        except InvalidOperation:
            return False
    return False


def _has_observation(value, *, fields: frozenset[str] = frozenset()) -> bool:
    if isinstance(value, (list, tuple)):
        return any(_has_observation(item, fields=fields) for item in value)
    if not isinstance(value, Mapping):
        return False
    if value.get("ok") is False or value.get("success") is False or value.get("error"):
        return False
    containers = _CONTAINERS.intersection(value)
    if containers:
        return any(_has_observation(value[key], fields=fields) for key in containers)
    for key, item in value.items():
        if key in _METADATA or key.startswith("_"):
            continue
        if isinstance(item, (Mapping, list, tuple)):
            if _has_observation(item, fields=fields):
                return True
        elif fields:
            if key in fields and _finite_decimal(item):
                return True
        elif item is not None and item != "":
            return True
    return False


def _collection_outcome(name, payload, *, zero_articles: bool = False):
    if not isinstance(payload, (dict, list)):
        return {"error": str(payload)[:160] or "Tool returned no structured evidence"}, False
    if isinstance(payload, dict) and (
        payload.get("status") in ("error", "failed", "failure")
        or payload.get("ok") is False or payload.get("success") is False or bool(payload.get("error"))
        or _retry_after(payload) is not None
    ):
        return payload, False
    fields = frozenset({"open", "high", "low", "close", "volume"}) if name == "get_market_data" else frozenset()
    if _has_observation(payload, fields=fields):
        return payload, True
    if zero_articles and isinstance(payload, dict) and payload.get("ok") is True:
        data = payload.get("data")
        if isinstance(data, dict) and data.get("articles") == []:
            return payload, True
    details = {"error": "Tool returned no usable observations"}
    if isinstance(payload, dict) and payload.get("_unresolved"):
        details["_unresolved"] = payload["_unresolved"]
    return details, False


def _failure_reason(payload) -> str:
    if not isinstance(payload, Mapping):
        return str(payload)[:160] or "Tool did not return usable evidence"
    message = str(payload.get("error") or "Tool did not return usable evidence")[:160]
    retry = _retry_after(payload)
    return f"{message} (retry after {ceil(retry)}s)" if retry is not None else message
