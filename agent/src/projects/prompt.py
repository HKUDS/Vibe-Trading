"""What the model is told about research projects each turn (#2518).

* The system prompt carries a fixed guideline line for every session (in
  ``product/context.py``) and, for an attached session, :func:`system_block`:
  the project's id, its escaped and length-capped name and question, and the
  evidence rule. The system prompt is rebuilt each turn, so an attach or a
  switch invalidates the cached prefix once.
* The changing part (idea stages and lifecycles, latest notes, monitoring) is
  :func:`state_block`, sent in ``<agent-state>`` only on the first attached
  turn, after it changed, or after the history was compacted. Each enriched
  user message stays in the history, so resending it every turn would repeat it.
* An unattached session gets :func:`recall_line` when a project clearly
  matches the message. It is separate from memory recall: memory's tokenizer
  makes every CJK character a token and keeps any score above zero, so nearly
  every Chinese message would match some project. Here words match whole
  (``eth`` is not found in ``method``) and CJK text, written without spaces,
  matches on character bigrams, so it takes three of them (or one word and
  two) for a clear match.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

#: Characters kept from a project name, question or idea title in the prompt.
_NAME_CHARS = 80
_QUESTION_CHARS = 300
_TITLE_CHARS = 80
_SUBJECT_CHARS = 80
#: Rows the state block lists.
_IDEA_ROWS = 20
_NOTE_ROWS = 5
#: Projects recall looks at, newest first.
_RECALL_PROJECTS = 200
_ASCII_STOPWORDS = frozenset({
    "and", "are", "but", "can", "does", "for", "from", "has", "have", "how", "not", "still", "that", "the",
    "this", "what", "when", "which", "why", "will", "with", "work", "works",
})
_ESCAPES = str.maketrans({"<": "‹", ">": "›", "«": "\"", "»": "\""})
_AS_OF_CHARS = 32
_TOKEN_SPLIT = re.compile(r"[^\w]+|_+", re.UNICODE)
#: Runs of Han, kana and Hangul: scripts written without spaces between words.
_CJK_RUN = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+")
#: A clear match: this many words, this many CJK bigrams, or one word and this many bigrams.
_MIN_WORDS = 2
_MIN_BIGRAMS = 3
_MIN_BIGRAMS_WITH_WORD = 2


def escape(text: Any, limit: int) -> str:
    """Make user text safe to place inside a prompt line.

    Args:
        text: Name, question or title.
        limit: Characters kept.

    Returns:
        One line without angle brackets or the «» quotes that frame it, cut
        at ``limit`` with an ellipsis.
    """
    flat = " ".join(str(text or "").split()).translate(_ESCAPES)
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def system_block(store: Any, project: Any) -> str:
    """The attached project's part of the system prompt.

    Args:
        store: Project store.
        project: The turn's :class:`~src.projects.session.SessionProject`, or None.

    Returns:
        The block, or ``""`` when nothing is attached or the project is gone.
    """
    if project is None or not project.attached:
        return ""
    record = store.get_project(project.project_id)
    if record is None:
        return ""
    lines = [
        "",
        "## Attached research project",
        "",
        f"This session works on research project {record.project_id}: «{escape(record.name, _NAME_CHARS)}».",
    ]
    if record.question:
        lines.append(f"Research question: «{escape(record.question, _QUESTION_CHARS)}».")
    lines += [
        "- Save this topic's hypotheses, strategies and findings with `project_write` and read them with "
        "`project`; load both with load_tools(names=[\"project\", \"project_write\"]) when they are not "
        "loaded. A save without project_id goes to this project.",
        "- When a saved result rests on runs this session produced, link them (`project_write` action `link`).",
        f"- Start a review with project(action='get', id='{record.project_id}'). Skip unavailable research links "
        "and explain the gaps. For each available study pass its study_id and report_sha256 to "
        "research_lab(action='show', request={'job_id': study_id, 'report_sha256': report_sha256}). "
        "For relevant investigation_revision references, use project(action='get', id=investigation_revision) "
        "and check investigation_check for changed or missing receipts, daily market files, snapshots and reports. "
        "For filed reviews compare review_checks idea_status separately from receipt and report status. "
        "Use paper_account(action='show', account_id=account_id) for linked simulations. Exclude provisional "
        "and hindsight closes. Cite each source ID and date.",
        "- Saved ideas, notes and run snapshots are earlier work, not evidence from this turn: re-fetch any "
        "price or figure before using it.",
    ]
    if project.pinned:
        lines.append("- The user attached this project. A save to another project is refused until the user "
                     "detaches it.")
    return "\n".join(lines) + "\n"


def state_block(store: Any, project: Any, *, compacted: bool) -> str:
    """The project summary for ``<agent-state>``, when the model needs it again.

    Records what was sent on ``project`` so the next turn can tell whether it changed.

    Args:
        store: Project store.
        project: The turn's session project, or None.
        compacted: Whether the history was compacted after the summary was last sent.

    Returns:
        The summary, or ``""`` when nothing is attached or it is already in the history.
    """
    if project is None or not project.attached or store.get_project(project.project_id) is None:
        return ""
    text = _summary(store, project.project_id)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    if digest == project.summary_digest and project.summary_turn and not compacted:
        return ""
    project.record_summary(digest, project.turn_id)
    return text


def _summary(store: Any, project_id: str) -> str:
    ideas = store.list_ideas(project_id=project_id)
    notes = store.list_notes(project_id)
    lines = [f'<project-state id="{project_id}" note="Saved project records, not evidence from this turn.">']
    if ideas:
        lines.append("ideas:")
        local_ids = {item.idea_id for item in ideas}
        for idea in ideas[:_IDEA_ROWS]:
            status = f"stage {idea.stage}" + (f", lifecycle {idea.lifecycle}" if idea.lifecycle else "")
            # Follow saved links without scanning bench histories or exposing
            # unrooted paths and identifiers from a different project.
            parent = getattr(idea, "derived_from", None)
            if isinstance(parent, str) and parent in local_ids and parent != idea.idea_id:
                status += f", derived from {escape(parent, 80)}"
            ref = getattr(idea, "run_ref", None)
            if isinstance(ref, dict) and ref.get("root") == "runs" and not ref.get("unrooted"):
                run = ref.get("path")
                if isinstance(run, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run):
                    status += f", run {run}"
            lines.append(f"- {idea.idea_id} [{idea.kind}] «{escape(idea.title, _TITLE_CHARS)}» — {status}")
        if len(ideas) > _IDEA_ROWS:
            lines.append(f"- … {len(ideas) - _IDEA_ROWS} more (project action search)")
    else:
        lines.append("ideas: none yet")
    if notes:
        lines.append("latest notes:")
        for note in notes[:_NOTE_ROWS]:
            as_of = f", data as of {escape(note.data_as_of, _AS_OF_CHARS)}" if note.data_as_of else ""
            lines.append(f"- {note.note_id} r{note.revision_number} «{escape(note.subject, _SUBJECT_CHARS)}»{as_of}")
    monitoring = [idea.idea_id for idea in ideas if idea.lifecycle in ("monitoring", "decayed")]
    if monitoring:
        lines.append("decay watch: " + ", ".join(monitoring))
    lines.append("</project-state>")
    return "\n".join(lines)


def _words(text: str) -> set[str]:
    """Whole words of three or more characters outside CJK runs, minus stopwords."""
    spaced = _CJK_RUN.sub(" ", str(text or "").lower())
    return {token for token in _TOKEN_SPLIT.split(spaced)
            if len(token) >= 3 and not token.isdigit() and token not in _ASCII_STOPWORDS}


def _bigrams(text: str) -> set[str]:
    """Character bigrams of the CJK runs in a text."""
    return {run[i:i + 2] for run in _CJK_RUN.findall(str(text or "")) for i in range(len(run) - 1)}


def _clear_match(words: set[str], bigrams: set[str]) -> bool:
    return (len(words) >= _MIN_WORDS or len(bigrams) >= _MIN_BIGRAMS
            or (len(words) >= 1 and len(bigrams) >= _MIN_BIGRAMS_WITH_WORD))


def _has_instrument(message: str, instrument: str) -> bool:
    symbol = instrument.strip()
    if len(symbol) < 2:
        return False
    pattern = rf"(?<![A-Za-z0-9.]){re.escape(symbol)}(?![A-Za-z0-9])"
    return re.search(pattern, message, flags=re.IGNORECASE) is not None


def recall_line(store: Any, message: str) -> str:
    """Suggest the project that clearly matches an unattached session's message.

    A project matches on its name, question and idea titles (two whole
    words, three CJK bigrams, or one word and two bigrams found in the
    message), or on one instrument of its ideas, case ignored.

    Args:
        store: Project store.
        message: The user's message.

    Returns:
        One block naming the best match, or ``""``.
    """
    message_words = _words(message)
    message_bigrams = _bigrams(message)
    best: tuple[int, str, Any, list[str]] | None = None
    for record in store.list_projects()[:_RECALL_PROJECTS]:
        if record.status != "active":
            continue
        ideas = store.list_ideas(project_id=record.project_id)
        texts = [record.name, record.question, *(idea.title for idea in ideas)]
        words: set[str] = set()
        bigrams: set[str] = set()
        for text in texts:
            words |= _words(text) & message_words
            bigrams |= _bigrams(text) & message_bigrams
        matched = sorted(words) + sorted(bigrams)
        instruments = sorted({i for idea in ideas for i in idea.instruments if _has_instrument(message, i)})
        if not _clear_match(words, bigrams) and not instruments:
            continue
        score = len(matched) + 2 * len(instruments)
        if best is None or (score, record.updated_at) > (best[0], best[1]):
            best = (score, record.updated_at, record, instruments or matched)
    if best is None:
        return ""
    record, why = best[2], best[3]
    return (
        '<project-recall note="A saved research project that may match this request; not evidence. '
        'Attach it (project_write action attach) only when the user is working on it.">\n'
        f"- {record.project_id}: «{escape(record.name, _NAME_CHARS)}» "
        f"(matched: {escape(', '.join(why[:4]), 60)})\n"
        "</project-recall>\n\n"
    )
