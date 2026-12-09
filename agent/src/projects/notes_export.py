"""Deterministic JSON and Markdown export of a note's revisions.

Ported from the research-artifact store: caller-controlled metadata renders as
literal text on one line, and each revision's content sits inside a fence
longer than any backtick run it contains, so an unclosed fence or HTML block
in one revision cannot swallow the evidence or the revisions after it.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from .models import NoteRevision


@dataclass(frozen=True)
class NoteExport:
    """A downloadable rendering of a note."""

    filename: str
    media_type: str
    content: str
    sha256: str

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form.

        Returns:
            The export as a dict.
        """
        return asdict(self)


def _inline(value: str) -> str:
    single_line = html.escape(" ".join(value.splitlines()))
    return re.sub(r"([\\`*_\[\]])", r"\\\1", single_line)


def _fence_for(text: str) -> str:
    longest_run = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest_run + 1)


def render_series(note_id: str, revisions: Sequence[NoteRevision], format: str = "json") -> NoteExport:
    """Render revisions, oldest first, without volatile metadata.

    Args:
        note_id: The note the revisions belong to.
        revisions: Revisions to include, oldest first.
        format: ``json`` or ``markdown``.

    Returns:
        The export.

    Raises:
        KeyError: If there are no revisions.
        ValueError: For an unknown format.
    """
    if not revisions:
        raise KeyError(f"note not found: {note_id}")
    if format == "json":
        content = json.dumps(
            {
                "schema_version": 1,
                "note_id": note_id,
                "revision_count": len(revisions),
                "revisions": [revision.to_dict() for revision in revisions],
            },
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        ) + "\n"
        media_type, extension = "application/json", "json"
    elif format == "markdown":
        last = revisions[-1]
        lines = [f"# {_inline(last.subject)}", ""]
        if last.universe:
            lines.extend([f"Universe: {_inline(last.universe)}", ""])
        lines.extend([f"Revisions: {len(revisions)}", ""])
        for revision in revisions:
            evidence_json = json.dumps(list(revision.evidence), ensure_ascii=False, indent=2, allow_nan=False)
            evidence_fence = _fence_for(evidence_json)
            content_fence = _fence_for(revision.content)
            lines.extend([
                f"## Revision {revision.revision_number}",
                "",
                f"Revision ID: {_inline(revision.revision_id)}",
                f"Previous revision ID: {_inline(revision.previous_revision_id or 'None')}",
                f"Data as of: {_inline(revision.data_as_of)}",
                f"Created at: {_inline(revision.created_at)}",
                f"Verification status: {_inline(revision.verification_status)}",
                f"Completeness: {_inline(revision.completeness)}",
                f"Evidence missing: {'yes' if revision.evidence_missing else 'no'}",
                f"Idea ID: {_inline(revision.idea_id or 'None')}",
                f"Goal ID: {_inline(revision.goal_id or 'None')}",
                f"Session ID: {_inline(revision.session_id or 'None')}",
                f"Run ID: {_inline(revision.run_id or 'None')}",
                "",
                f"{content_fence}markdown\n{revision.content}\n{content_fence}",
                "",
                "### Evidence",
                "",
                evidence_fence + "json",
                evidence_json,
                evidence_fence,
                "",
            ])
        content = "\n".join(lines)
        media_type, extension = "text/markdown; charset=utf-8", "md"
    else:
        raise ValueError("export format must be 'json' or 'markdown'")
    return NoteExport(
        filename=f"{note_id}.{extension}",
        media_type=media_type,
        content=content,
        sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )
