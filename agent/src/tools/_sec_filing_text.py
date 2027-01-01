"""Extract citable passages from a single EDGAR HTML primary document."""

from __future__ import annotations

import re
from collections.abc import Iterator
from html.parser import HTMLParser
from itertools import chain, pairwise
from typing import Any

from src.tools._result_paging import page_metadata

_ITEM_NUMBER = r"[0-9]{1,2}(?:\.[0-9]{2}|[a-z])?"
# The number must be whole: "Item 9.01 of this report" is prose, never Item 9.
# A lettered subpart ("ITEM 9.01(d). Exhibits") still heads the parent item.
_ITEM_HEADING = re.compile(
    rf"^(?i:item\s+({_ITEM_NUMBER}))\b(?!\.[0-9])(?i:\s*\([a-z0-9]{{1,3}}\))?"
    r"(?=\s*[.:–—-]|\s*$|\s+[A-Z])"
)
# An exhibit-list entry ("Exhibit 99.1 Press Release ...") is item content.
_EXHIBIT_ENTRY = re.compile(r"exhibit\s+[0-9]+(?:\.[0-9]+)?\s+\S", re.I)
# The report's statutory signing attestation ends the last item's disclosure.
_SIGNATURE_ATTESTATION = re.compile(
    r"pursuant to the requirements of the securities exchange act of 1934,.{0,80}?"
    r"duly caused this report to be signed",
    re.I | re.S,
)
_ITEM_SELECTOR = re.compile(rf"(?:item\s+)?({_ITEM_NUMBER})\.?", re.IGNORECASE)
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCKS = _HEADINGS | {
    "p",
    "div",
    "li",
    "tr",
    "br",
    "section",
    "article",
    "table",
    "pre",
}
_HIDDEN = {"head", "script", "style", "template", "noscript", "ix:header", "ix:hidden"}
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I
)
_MAX_HEADING = 160
_MAX_EXCERPTS = 4
_PASSAGE_CHARS = 700
_SENTENCE_BREAK = re.compile(r"""[.!?]["'”’)\]]* (?=[A-Z0-9"'“‘(])""")
_CONTROLS = str.maketrans({i: " " for i in range(32)})
_PAGE_FOOTER = re.compile(
    r"(?:[^|]+\|\s*(?:\d{4}\s+)?(?:Form\s+[\w ./-]+|(?:10-[KQ]|8-K|20-F|40-F)(?:/A)?)"
    r"\s*\|\s*(?:Page\s+)?|Page\s+)\d+(?:\s+of\s+\d+)?",
    re.I,
)


def item_number(value: str) -> str:
    """Normalize an SEC item selector.

    Args:
        value: Item number with an optional "Item" prefix, e.g. "Item 1A" or "2.02".

    Returns:
        The uppercase item number without the prefix or trailing period.

    Raises:
        ValueError: The selector is not a valid SEC item number.
    """
    match = _ITEM_SELECTOR.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise ValueError("item must be an SEC item number such as '1A' or '2.02'")
    return match.group(1).upper()


class _FilingHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, bool, bool]] = []
        self._parts: list[str] = []
        self._hidden_tag = ""
        self._hidden_depth = 0
        self._heading = False
        self._inside_link = False
        self._linked = False
        self._row_depth = 0
        self._body_depth = 0

    def flush(self) -> None:
        text = " ".join("".join(self._parts).translate(_CONTROLS).split())
        short = len(text) <= _MAX_HEADING
        boilerplate = short and (
            _PAGE_FOOTER.fullmatch(text)
            or (self._linked and text.casefold() == "table of contents")
        )
        if text and not boilerplate:
            # Filers often use a styled div or span for a subheading. Keep
            # table values and short answers to disclosure items as body text.
            subheading = (
                short
                and not self._row_depth
                and not self._body_depth
                and any(c.isalpha() for c in text)
                and text.casefold() not in {"none", "not applicable", "n/a"}
                and not _EXHIBIT_ENTRY.match(text)
                and not text.rstrip("\"'”’)]").endswith((".", "!", "?", "…", ";", ","))
            )
            self.blocks.append((text, self._heading or subheading, self._linked))
        self._parts.clear()
        self._linked = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._hidden_depth:
            if tag == self._hidden_tag:
                self._hidden_depth += 1
            return
        attributes = dict(attrs)
        if tag not in _VOID and (
            tag in _HIDDEN
            or "hidden" in attributes
            or (attributes.get("aria-hidden") or "").lower() == "true"
            or _HIDDEN_STYLE.search(attributes.get("style") or "")
        ):
            self._hidden_tag = tag
            self._hidden_depth = 1
            return
        if tag == "tr":
            self.flush()
            self._row_depth += 1
        elif tag in _BLOCKS:
            if self._row_depth:
                self._parts.append(" ")
            else:
                self.flush()
        if tag in _HEADINGS:
            self._heading = True
        elif tag in {"li", "pre"}:
            self._body_depth += 1
        elif tag in {"td", "th"}:
            self._parts.append(" ")
        elif tag == "a":
            self._inside_link = (attributes.get("href") or "").startswith("#")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden_depth:
            if tag == self._hidden_tag:
                self._hidden_depth -= 1
            return
        if tag == "tr":
            self.flush()
            self._row_depth = max(0, self._row_depth - 1)
        elif tag in _BLOCKS:
            if self._row_depth:
                self._parts.append(" ")
            else:
                self.flush()
        if tag in _HEADINGS:
            self._heading = False
        elif tag in {"li", "pre"}:
            self._body_depth = max(0, self._body_depth - 1)
        elif tag == "a":
            self._inside_link = False

    def handle_data(self, data: str) -> None:
        if not self._hidden_depth:
            self._parts.append(data)
            if self._inside_link and data.strip():
                self._linked = True


def _blocks(html: str) -> Iterator[tuple[str, bool, bool]]:
    parser = _FilingHTML()
    chunk_size = 64 * 1024
    for start in range(0, len(html), chunk_size):
        parser.feed(html[start : start + chunk_size])
        yield from parser.blocks
        parser.blocks.clear()
    parser.close()
    parser.flush()
    yield from parser.blocks


def _passages(text: str) -> Iterator[str]:
    """Split long paragraphs into citable passages, preferring complete sentences."""
    start = 0
    while len(text) - start > _PASSAGE_CHARS:
        end = start + _PASSAGE_CHARS
        # Balance the final pair so a few trailing words do not consume a slot.
        target = min(end, start + (len(text) - start) // 2)
        breaks = _SENTENCE_BREAK.finditer(text, (start + target) // 2, end + 2)
        space = min(
            (match.end() - 1 for match in breaks),
            key=lambda position: abs(position - target),
            default=-1,
        )
        if space < 0:
            space = text.find(" ", target, end + 1)
        if space < 0:
            space = text.rfind(" ", start, end + 1)
        if space < 0:
            yield text[start:end]
            start = end
        else:
            yield text[start:space]
            start = space + 1
    yield text[start:]


def iter_passages(html: str, item: str | None) -> Iterator[tuple[str | None, str]]:
    """Read visible headings and passages once for a local filing or an Agent page."""
    original = 0
    selected = item is None
    heading = None
    # One block of lookahead: a "Signature" label laid out as a table cell is
    # body text, and only the attestation after it says it ends the item.
    blocks = chain(_blocks(html), [("", False, False)])
    for (text, heading_tag, linked), (next_text, _, _) in pairwise(blocks):
        if (
            item
            and selected
            and text.casefold().rstrip(":.") in {"signature", "signatures"}
            and _SIGNATURE_ATTESTATION.match(next_text)
        ):
            break
        match = _ITEM_HEADING.match(text) if len(text) <= _MAX_HEADING else None
        # EDGAR contents tables often repeat the exact heading as a fragment link.
        if match and (
            linked or re.search(r"\s(?:\.{2,}\s*)?[0-9]+$", text[match.end() :])
        ):
            continue
        if match:
            number = match.group(1).upper()
            if item and selected and number != item:
                break
            selected = item is None or number == item
            heading = text
        elif selected and heading_tag and len(text) <= _MAX_HEADING:
            heading = text
        elif selected:
            if item and _SIGNATURE_ATTESTATION.match(text):
                break
            for passage in _passages(text):
                original += 1
                yield heading, passage
    if original == 0:
        if item and not selected:
            raise ValueError(f"Could not locate Item {item} in the primary document")
        raise ValueError("The selected filing or item contains no readable body text")


def extract_excerpts(
    html: str, item: str | None = None, *, offset: int = 0, limit: int = _MAX_EXCERPTS, find: str | None = None
) -> dict[str, Any]:
    """Return ordered, bounded passages for the document or its first matching item.

    Args:
        html: Decoded primary-document HTML.
        item: Normalized SEC item number, if a specific item was requested.
        offset: Zero-based passage index within the selected document or item.
        limit: Maximum passages on this page, capped at four.
        find: Optional literal within each displayed passage, case-insensitive.

    Returns:
        Excerpts with their headings, page counts, and a continuation offset.

    Raises:
        ValueError: The requested item or its visible body text was unavailable.
    """
    needle = find.casefold() if find else ""
    excerpts = []
    total = 0
    page_end = offset + min(limit, _MAX_EXCERPTS)
    for position, (heading, passage) in enumerate(iter_passages(html, item)):
        if needle and needle not in passage.casefold():
            continue
        if offset <= total < page_end:
            excerpt = {"heading": heading, "text": passage}
            if needle:
                excerpt["source_offset"] = position
            excerpts.append(excerpt)
        total += 1
    paging = page_metadata(total, offset, len(excerpts))
    return {"excerpts": excerpts, "truncated": not paging["complete"], "paging": paging}
