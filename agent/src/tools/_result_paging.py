"""Fit a list of records into one tool result without dropping the tail silently.

A tool result is cut at :data:`src.config.limits.TOOL_RESULT_LIMIT` characters.
For a JSON envelope that cut lands mid-structure, so the model receives a broken
fragment and — worse — reads the records that survived as if they were the whole
answer. Measured live before this existed:
``get_financial_statements("AAPL.US", statement="income", period="quarter")``
serialized to 28,498 characters for 40 quarters and delivered roughly 12.

Records are therefore paged whole. The envelope carries a ``paging`` block
stating the total, what was returned, and where to resume, so a partial answer
is self-describing rather than indistinguishable from a complete one.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from src.config.limits import TOOL_RESULT_LIMIT
from src.utils.json_values import dump_market_result


_PAGE_TOO_LARGE = json.dumps({
    "ok": False,
    "code": "page_too_large",
    "error": "Page exceeds the result limit. Narrow the query.",
}, separators=(",", ":"))
MIN_RESULT_PAGE_LIMIT = len(_PAGE_TOO_LARGE)


def page_metadata(total: int, offset: int, returned: int) -> dict[str, Any]:
    """Describe a page of a stable, ordered result set.

    Args:
        total: Number of records in the full selection.
        offset: Zero-based index requested by the caller.
        returned: Number of records returned on this page.

    Returns:
        Page counts and the next record index, or None at the end.
    """
    end = offset + returned
    return {
        "total": total,
        "offset": offset,
        "returned": returned,
        "next_offset": end if end < total else None,
        "complete": end >= total,
    }


def fit_records(
    records: list[Any],
    offset: int,
    build: Callable[[list[Any], dict[str, Any]], dict[str, Any]],
    *,
    limit: int = TOOL_RESULT_LIMIT,
    max_records: int | None = None,
) -> str:
    """Serialize the largest whole-record page of ``records[offset:]`` that fits.

    Args:
        records: All available records, newest first by the caller's ordering.
        offset: Index to start the page at.
        build: Callback taking ``(page, paging_meta)`` and returning the full
            envelope dict to serialize.
        limit: Character budget for the serialized envelope. Must be at least
            ``MIN_RESULT_PAGE_LIMIT`` to fit the paging error.
        max_records: Optional ceiling on records per page, applied before the
            character budget.

    Returns:
        A JSON envelope containing whole records, or a compact error asking the
        caller to narrow the query if even the minimum page exceeds the limit.

    Raises:
        ValueError: If the character budget cannot hold the paging error.
    """
    if limit < MIN_RESULT_PAGE_LIMIT:
        raise ValueError(f"limit must be at least {MIN_RESULT_PAGE_LIMIT} characters")

    remaining = records[offset:]
    count = len(remaining)
    if max_records is not None:
        count = min(count, max_records)

    while True:
        page = remaining[:count]
        meta = page_metadata(len(records), offset, len(page))
        payload = dump_market_result(build(page, meta))
        if len(payload) <= limit:
            return payload
        if count <= 1:
            # A wide statement can fit whole once JSON whitespace is removed.
            compact = json.dumps(json.loads(payload), ensure_ascii=False, separators=(",", ":"))
            return compact if len(compact) <= limit else _PAGE_TOO_LARGE
        # Shrink proportionally to the overflow, then one further so a page of
        # unusually wide records still converges in a couple of rounds.
        count = max(1, min(count - 1, int(count * limit / len(payload))))


def clamp_limit(value: Any, *, default: int, maximum: int) -> int:
    """Bound a requested row count to the provider's supported range.

    Args:
        value: Requested row count.
        default: Fallback for absent or non-numeric values.
        maximum: Inclusive row cap.

    Returns:
        A count between one and the cap.
    """
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(1, min(count, maximum))
