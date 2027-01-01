"""Load skill tool: load a skill document as a skeleton, a section, or pages.

Skill documents *are* the implementation for a large part of this product — the
bond maths, the implied-vol solver, the impact models and the China market
structure all live in markdown the agent reads and executes. A tool result is
capped at :data:`src.config.limits.TOOL_RESULT_LIMIT` characters, and measured on
the bundled corpus 35 of the 88 skills do not fit one result: ``tushare``
delivers 9.1% of its 102,890 characters in a page, ``social-media-intelligence``
23.2%, ``options-payoff`` 32.0%.

Character paging alone makes those documents reachable but not usable — to see
one named section the agent has to walk every page before it. So an oversized
document is answered first with a *skeleton*: the heading tree, each section's
size and first line, plus the document's own opening text. The agent then names
the section it wants. Sequential ``offset`` paging is unchanged and remains the
escape hatch for documents with no headings, and for reading a giant section
whole.

Short skills — the 53 that fit — are returned complete in one call exactly as
before, and the trigger is the delivered envelope rather than a size guess, so a
document that fits by one character is never turned into a map.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from src.product.resources.skill_pages import encode_skill_page
from src.product.resources.skills import (
    SkillSection,
    SkillsLoader,
    find_sections,
    qualified_path,
    split_sections,
)
from src.agent.tools import BaseTool
from src.config.limits import TOOL_RESULT_LIMIT

# Characters of skill body per page. The cap applies to the whole serialized
# envelope, so this leaves room for the surrounding JSON keys and counters.
_PAGE_CHARS = TOOL_RESULT_LIMIT - 600

# Ceiling on the rendered heading map, so the skeleton never crowds out the
# document text that ships alongside it.
_OUTLINE_CHARS = 4_500

# Section titles listed back when a requested section does not exist.
_SUGGEST_SECTIONS = 40


def _render_outline(name: str, sections: List[SkillSection], total: int) -> str:
    """Render the heading tree of a skill within :data:`_OUTLINE_CHARS`.

    Detail is dropped in tiers rather than cutting the tail, so the agent always
    sees the complete list of section names it is allowed to ask for.

    Args:
        name: Skill name, echoed into the usage hint.
        sections: Output of :func:`src.product.resources.skills.split_sections`.
        total: Length of the whole document.

    Returns:
        A markdown outline, truncated with a notice only as a last resort.
    """
    header = (
        f"{len(sections)} sections, {total:,} characters total. Only the opening "
        f"text is in `content`.\nCall load_skill(name={name!r}, "
        f'section="<copy a label below verbatim>") to pull one section in full, or '
        f"load_skill(name={name!r}, offset=<next_offset>) to keep reading "
        f"straight through.\nSizes include nested subsections."
    )
    # A title that occurs twice cannot be addressed by name, so those entries —
    # and only those — are listed by their full "Parent > Child" path. Without
    # this the agent copies a name out of the outline and silently receives the
    # other section of the same name.
    repeated = {
        title
        for title in (s.title for s in sections)
        if sum(1 for s in sections if s.title == title) > 1
    }
    labels = [
        qualified_path(sections, index) if section.title in repeated else section.title
        for index, section in enumerate(sections)
    ]

    text = ""
    for with_summary, max_level in ((True, 6), (False, 6), (False, 2)):
        lines = [header]
        for section, label in zip(sections, labels):
            if section.level > max_level:
                continue
            line = f"{'  ' * (section.level - 1)}- {label} ({section.chars:,} chars)"
            if with_summary and section.summary:
                line += f" — {section.summary}"
            lines.append(line)
        text = "\n".join(lines)
        if len(text) <= _OUTLINE_CHARS:
            return text
    return text[: _OUTLINE_CHARS - 40].rstrip() + "\n… outline truncated."


def _error(message: str) -> str:
    """Return the shared error envelope."""
    return json.dumps({"status": "error", "content": message}, ensure_ascii=False)


class LoadSkillTool(BaseTool):
    """Load the documentation for a named skill, whole or section by section."""

    name = "load_skill"
    description = (
        "Load the documentation of a named skill, to learn unfamiliar strategy "
        "patterns or workflows before starting. A skill that "
        "fits comes back complete. A long one comes back as an outline of its "
        "sections plus its opening text: call again with section=\"<title from "
        "the outline>\" for that section in full, or with offset=next_offset to "
        "read straight through. Follow next_call for partial pages. The first read lists reference "
        "files under resources; read them with read_file when a step needs them."
    )
    catalog_summary = "Read a workflow or a specific section."
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Skill name (e.g. 'strategy-generate', 'momentum')"},
            "section": {
                "type": "string",
                "description": (
                    "Label of one section from a previous outline result, copied "
                    "verbatim. Returns that heading and everything under it. A "
                    "title the document uses twice must be given as the "
                    '"Parent > Child" path the outline shows for it.'
                ),
            },
            "offset": {
                "type": "integer",
                "description": (
                    "Character offset to read from; defaults to 0. Pass the "
                    "next_offset value from a previous call to continue. With "
                    "section set, the offset is relative to that section."
                ),
            },
        },
        "required": ["name"],
    }
    repeatable = True

    def __init__(
        self,
        skills_loader: SkillsLoader | None = None,
        allowed_skills: "frozenset[str] | None" = None,
    ) -> None:
        """Initialize LoadSkillTool.

        Args:
            skills_loader: SkillsLoader instance; creates one automatically if omitted.
            allowed_skills: When not ``None``, only these skill names may be
                loaded; any other name fails closed with an error listing the
                allowed set. ``None`` (the default) keeps the historical
                unrestricted behavior. Swarm workers receive their spec's
                ``skills`` list here so the documented per-agent skill
                boundary is enforced at runtime, not only in the prompt.
        """
        self._loader = skills_loader or SkillsLoader()
        self._allowed_skills = allowed_skills

    def execute(self, **kwargs: Any) -> str:
        """Load a skill as a skeleton, a named section, or a character page.

        Args:
            **kwargs: Must include ``name``; may include ``section`` and
                ``offset``.

        Returns:
            A JSON envelope whose ``mode`` says which of the three it is. Every
            mode carries ``offset``, ``next_offset`` and ``complete`` so a
            partial read is never mistaken for the whole thing; in ``section``
            mode those counters describe the section, and ``document_chars``
            gives the size of the document it came from.

        Raises:
            KeyError: If ``name`` is missing.
        """
        name = kwargs["name"]
        if self._allowed_skills is not None and name not in self._allowed_skills:
            allowed = ", ".join(sorted(self._allowed_skills)) or "(none)"
            return _error(
                f"Error: skill {name!r} is outside the skill allowlist for this "
                f"context. Allowed skills: {allowed}"
            )
        content = self._loader.get_content(name)
        if content.startswith("Error:"):
            return json.dumps({"status": "error", "content": content}, ensure_ascii=False)

        raw_offset = kwargs.get("offset")
        try:
            offset = max(int(raw_offset or 0), 0)
        except (TypeError, ValueError):
            return _error("Error: offset must be an integer")

        total = len(content)
        section_name = (kwargs.get("section") or "").strip()

        if section_name:
            sections = split_sections(content)
            matches = find_sections(sections, section_name)
            if not matches:
                titles = ", ".join(repr(s.title) for s in sections[:_SUGGEST_SECTIONS])
                return _error(
                    f"Error: skill {name!r} has no section {section_name!r}. "
                    f"Sections: {titles or '(none — this document has no headings)'}"
                )
            if len(matches) > 1:
                # Returning the first would be a silent wrong answer: the caller
                # asked for a name that names two different spans.
                paths = ", ".join(
                    repr(qualified_path(sections, sections.index(match)))
                    for match in matches[:_SUGGEST_SECTIONS]
                )
                return _error(
                    f"Error: section {section_name!r} is ambiguous in skill {name!r} "
                    f"({len(matches)} sections match). Re-request one of: {paths}"
                )
            section = matches[0]
            body = content[section.start : section.end]
            if offset >= len(body):
                return _error(
                    f"Error: offset {offset} is past the end of section "
                    f"{section.title!r} ({len(body)} characters)"
                )
            return encode_skill_page({
                "status": "ok", "mode": "section", "section": section.title,
                "section_start": section.start, "total_chars": len(body),
                "document_chars": total, "offset": offset,
                "content": body[offset : offset + _PAGE_CHARS],
            }, name, section_name) or _error("Skill section metadata exceeds the delivery limit.")

        if offset >= total and total:
            return _error(
                f"Error: offset {offset} is past the end of skill {name!r} "
                f"({total} characters)"
            )

        # Only the opening read lists the files beside SKILL.md; a later page
        # or section would repeat the same list.
        opening: Dict[str, Any] = {}
        if raw_offset is None:
            resources = self._loader.get_resources(name)
            if resources:
                opening["resources"] = resources

        page = {
            "status": "ok", "mode": "document", "total_chars": total, **opening,
            "offset": offset, "content": content[offset : offset + _PAGE_CHARS],
        }
        document = encode_skill_page(page, name)
        if document is None:
            return _error("Skill resources exceed the delivery limit. Retry with offset=0.")
        if raw_offset is not None or json.loads(document)["complete"]:
            return document
        sections = split_sections(content)
        if not sections:
            return document
        # Prefer the opening text alone if the optional outline cannot fit.
        page.update(mode="outline", section_count=len(sections),
                    outline=_render_outline(name, sections, total))
        return encode_skill_page(page, name) or document
