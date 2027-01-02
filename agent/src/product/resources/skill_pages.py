"""Serialize skill pages against the actual delivery budget."""

import json
from typing import Any

from src.config.limits import TOOL_RESULT_LIMIT


def encode_skill_page(page: dict[str, Any], name: str, section: str = "") -> str | None:
    """Fit a page after all metadata changes, preserving source offsets.

    Args:
        page: Result with content, source offset and total character count.
        name: Requested skill.
        section: Original selector, including any disambiguating parent path.

    Returns:
        Serialized result or None if even the metadata leaves no room for text.
    """
    text = page["content"]
    offset = page["offset"]

    def encode(size: int) -> str:
        end = offset + size
        complete = end == page["total_chars"]
        result = dict(page, content=text[:size], complete=complete,
                      next_offset=None if complete else end)
        if not complete:
            args = {"name": name, "offset": end}
            if section:
                args["section"] = section
            result["next_call"] = {"name": "load_skill", "arguments": args}
        return json.dumps(result, ensure_ascii=False)

    # A complete page has no continuation, so test it before searching the
    # strictly increasing sizes of incomplete pages (including JSON escapes).
    full = encode(len(text))
    if len(full) <= TOOL_RESULT_LIMIT:
        return full
    best = None
    low, high = 1, len(text) - 1
    while low <= high:
        mid = (low + high) // 2
        candidate = encode(mid)
        if len(candidate) <= TOOL_RESULT_LIMIT:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    return best
