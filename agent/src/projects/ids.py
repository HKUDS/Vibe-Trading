"""Immutable ids for projects, ideas and notes.

Every id that arrives from a user, the API or MCP is matched against
:data:`ID_RE` before it is joined onto a path, so a crafted id can never
reach outside the project root.
"""

from __future__ import annotations

import re
import uuid

PREFIXES = ("prj", "idea", "note")
ID_RE = re.compile(r"^(prj|idea|note)_[0-9a-f]{12}$")


def new_id(prefix: str) -> str:
    """Return a fresh id with the given prefix.

    Args:
        prefix: One of :data:`PREFIXES`.

    Returns:
        An id such as ``idea_3f2a9c0d1b7e``.

    Raises:
        ValueError: If the prefix is unknown.
    """
    if prefix not in PREFIXES:
        raise ValueError(f"unknown id prefix: {prefix!r}")
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def check_id(value: object, prefix: str) -> str:
    """Validate an id of one kind.

    Args:
        value: Candidate id from any caller.
        prefix: Expected prefix.

    Returns:
        The id, stripped.

    Raises:
        ValueError: If the value is not a well-formed id of that kind.
    """
    text = str(value or "").strip()
    match = ID_RE.match(text)
    if not match or match.group(1) != prefix:
        raise ValueError(f"not a valid {prefix} id: {text[:40]!r}")
    return text


def kind_of(value: object) -> str | None:
    """Return the prefix of a well-formed id, or None.

    Args:
        value: Candidate id.

    Returns:
        ``"prj"``, ``"idea"`` or ``"note"``; None when malformed.
    """
    match = ID_RE.match(str(value or "").strip())
    return match.group(1) if match else None
