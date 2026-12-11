"""Bounded previews of live research evidence for Desk models."""

from collections.abc import Mapping
from itertools import islice
from math import isfinite


_SERIES_LIMIT = 4
_FIELD_LIMIT = 8
_TEXT_LIMIT = 120
_DATE_FIELDS = ("date", "trade_date", "timestamp", "REPORT_DATE", "published", "observed_at", "as_of")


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
