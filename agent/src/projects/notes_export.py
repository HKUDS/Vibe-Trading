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
from typing import Any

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


def _inline(value: object) -> str:
    single_line = html.escape(" ".join(str(value).splitlines()))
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


def _fenced(content: str, language: str) -> str:
    longest_run = max((len(run) for run in re.findall(r"`+", content)), default=0)
    fence = "`" * max(3, longest_run + 1)
    return f"{fence}{language}\n{content}\n{fence}"


def _markdown_comparison(comparison: dict[str, Any]) -> str:
    content = comparison["content"]
    evidence = comparison["evidence"]
    metadata = comparison["metadata"]
    lines = [
        "# Note revision comparison",
        "",
        f"Note ID: {_inline(comparison['note_id'])}",
        "",
    ]
    for label, revision in (("From", comparison["from"]), ("To", comparison["to"])):
        lines.extend(
            [
                f"{label} revision: r{revision['revision_number']}",
                f"Revision ID: {_inline(revision['revision_id'])}",
                f"Created at: {_inline(revision['created_at'])}",
                f"Content SHA-256: {_inline(revision['content_hash'])}",
                f"Provenance SHA-256: {_inline(revision['provenance_hash'])}",
                "",
            ]
        )
    lines.extend(
        [
            "## Content",
            "",
            f"Changed: {'yes' if content['changed'] else 'no'}",
            f"Lines: {content['from_line_count']} -> {content['to_line_count']}",
            f"Newline style: {_inline(content['from_newline_style'])} -> {_inline(content['to_newline_style'])}",
            f"From SHA-256: {_inline(content['from_hash'])}",
            f"To SHA-256: {_inline(content['to_hash'])}",
            "",
        ]
    )
    if content["diff"]:
        lines.extend([_fenced("\n".join(content["diff"]), "diff"), ""])
    else:
        lines.extend(["No content changes.", ""])
    if content["truncated"]:
        lines.extend(
            [
                f"Diff truncated after {len(content['diff'])} generated lines. "
                "Full-content hashes and line counts cover the complete selected revisions.",
                "",
            ]
        )
    evidence_json = json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False)
    lines.extend(
        [
            "## Evidence",
            "",
            f"Changed: {'yes' if evidence['changed'] else 'no'}",
            f"Added: {len(evidence['added'])}",
            f"Removed: {len(evidence['removed'])}",
            f"Unchanged: {evidence['unchanged_count']}",
            f"Order changed: {'yes' if evidence['order_changed'] else 'no'}",
            "",
            _fenced(evidence_json, "json"),
            "",
            "## Metadata",
            "",
        ]
    )
    if metadata:
        metadata_json = json.dumps(metadata, ensure_ascii=False, indent=2, allow_nan=False)
        lines.extend([_fenced(metadata_json, "json"), ""])
    else:
        lines.extend(["No metadata changes.", ""])
    lines.extend(["Read-only comparison. Exporting does not revalidate research.", ""])
    return "\n".join(lines)


def render_comparison_export(comparison: dict[str, Any], format: str = "json") -> NoteExport:
    """Render one exact comparison without adding volatile export metadata.

    Args:
        comparison: Output of ``compare_revisions``.
        format: ``"json"`` or ``"markdown"``.

    Returns:
        A ``NoteExport`` named ``<note_id>-r<from>-r<to>.<ext>`` with its media type, content
        and the SHA-256 hex digest of the UTF-8 content.

    Raises:
        ValueError: if *format* is not ``"json"`` or ``"markdown"``.
    """
    note_id = comparison["note_id"]
    from_number = comparison["from"]["revision_number"]
    to_number = comparison["to"]["revision_number"]
    stem = f"{note_id}-r{from_number}-r{to_number}"
    if format == "json":
        content = (
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "note_revision_comparison",
                    "comparison": comparison,
                },
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )
            + "\n"
        )
        filename = f"{stem}.json"
        media_type = "application/json"
    elif format == "markdown":
        content = _markdown_comparison(comparison)
        filename = f"{stem}.md"
        media_type = "text/markdown; charset=utf-8"
    else:
        raise ValueError("export format must be 'json' or 'markdown'")
    return NoteExport(
        filename=filename,
        media_type=media_type,
        content=content,
        sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )
