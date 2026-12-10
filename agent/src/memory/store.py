"""File-based cross-session memory: the user's profile, notes, theses and journal.

Layout under ``<runtime root>/memory/``::

    USER.md                  written by the user; the model only reads it
    MEMORY.md                generated index, rebuilt after every write
    notes/<kind>_<slug>.md   preferences, rules, facts, views, context
    theses/<SYMBOL>.md       one investment thesis per instrument (see theses.py)
    journal/YYYY-MM-DD.md    one line per finished turn (see journal.py)

Files are the only store. A note without ``source: agent`` was written or
edited by the user and the model may not overwrite or delete it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock, get_ident
from typing import Any, Iterable, Optional

import yaml

from src.config.paths import get_runtime_root
from src.memory import KANA_HANGUL
from src.product.resources.frontmatter import parse_frontmatter

logger = logging.getLogger(__name__)

MEMORY_BASE = get_runtime_root() / "memory"
KINDS = ("preference", "rule", "fact", "view", "context")
SOURCES = ("agent", "user")

#: Tools called earlier in the current turn, bound by the tool invocation layer
#: so a saved note records what the model had read before writing it.
turn_inputs: ContextVar[tuple[str, ...]] = ContextVar("memory_turn_inputs", default=())

_NON_LATIN = "一-鿿㐀-䶿฀-๿ؠ-يא-תЀ-ӿ"
_TOKEN_RE = re.compile(rf"[a-zA-Z0-9]{{2,}}|[{_NON_LATIN}{KANA_HANGUL}]")
_SLUG_DISALLOWED_RE = re.compile(rf"[^a-z0-9_\-{_NON_LATIN}{KANA_HANGUL}]")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
# How cards are printed when they are grouped: fours (Visa, Mastercard, Discover, 19-digit
# Maestro ends short), or 4-6-5 / 4-6-4 (Amex, Diners). Any other grouping is not a card.
# Live eval 2026-12-10 (#2518 V1): an SEC accession number, 0001045810-26-000095, passes Luhn,
# grouped and in its URL form 000104581026000095.
_CARD_GROUPS = ((4, 6, 5), (4, 6, 4))
# A government identity number: a named ID document followed closely by a code with 5+ digits,
# or a US SSN shape. Live eval 2026-12-09 (SP-Mem finance): a note said it had "deliberately not
# stored" a passport number and wrote the number into that same sentence.
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ID_NUMBER_RE = re.compile(
    r"(?i)(?:passport|national[ _-]?id|identity (?:card|number)|id[ _-]?(?:number|no\.?|card)|"
    r"social security|\bssn\b|tax[ _-]?id|\btin\b|driver'?s? licen[cs]e|身份证|护照|证件号|社保号)"
    r"[^\d\n]{0,40}(?P<code>[A-Z0-9][A-Z0-9 \-]{3,}\d{2})"
    r"|(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"
)


FORGOTTEN = "(question removed: a note saved in this turn was forgotten)"


class MemoryRefused(ValueError):
    """A write the memory layer refuses: user-owned target or sensitive content."""


@lru_cache(maxsize=1)
def settings() -> dict[str, Any]:
    """Load ``memory.yaml`` once.

    Returns:
        The parsed settings mapping.
    """
    return yaml.safe_load((Path(__file__).with_name("memory.yaml")).read_text(encoding="utf-8"))


def limit(name: str) -> int:
    """Return one integer from the ``limits`` block of ``memory.yaml``.

    Args:
        name: Key inside ``limits``.

    Returns:
        The configured value.
    """
    return int(settings()["limits"][name])


def tokenize(text: str) -> set[str]:
    """Split text into recall tokens: ASCII words of 2+ chars and single non-Latin letters.

    Args:
        text: Any text.

    Returns:
        Lower-cased token set.
    """
    return set(_TOKEN_RE.findall(text.lower())) - _stopwords()


@lru_cache(maxsize=1)
def _stopwords() -> frozenset[str]:
    return frozenset(settings().get("recall_stopwords") or ())


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def find_sensitive(text: str) -> Optional[str]:
    """Name the kind of secret in ``text``, if any.

    Args:
        text: Content about to be stored.

    Returns:
        ``"credential"`` when the redaction layer would scrub something,
        ``"card number"`` for a 13-19 digit run passing the Luhn check, not starting
        with 0 and unbroken or grouped the way cards are printed,
        ``"identity number"`` for a passport / national ID / SSN-style number, else None.
    """
    from src.tools.redaction import redact_text

    if redact_text(text) != text:
        return "credential"
    for match in _CARD_RE.finditer(text):
        groups = tuple(len(g) for g in re.split(r"[ -]", match.group()))
        if len(groups) > 1 and groups not in _CARD_GROUPS and (
                any(n != 4 for n in groups[:-1]) or groups[-1] > 4):
            continue
        digits = "".join(re.split(r"[ -]", match.group()))
        # Major industry identifier 0 is never issued to a payment card (ISO/IEC 7812);
        # zero-padded ids such as EDGAR accession numbers start with it.
        if 13 <= len(digits) <= 19 and digits[0] != "0" and _luhn(digits):
            return "card number"
    for match in _ID_NUMBER_RE.finditer(text):
        code = (match.group("code") or match.group()).strip()
        if _DATE_RE.fullmatch(code):
            continue
        if sum(ch.isdigit() for ch in code) >= 5:
            return "identity number"
    return None


def utc_now() -> datetime:
    """Return the current UTC time (patched in tests).

    Returns:
        Timezone-aware ``datetime`` in UTC.
    """
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: object, fallback: float) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback, timezone.utc)


def _scalar(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def _as_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, list):
        return tuple(str(v) for v in value if str(v).strip())
    if isinstance(value, str) and value.strip():
        return tuple(v.strip() for v in value.split(",") if v.strip())
    return ()


def _yaml_value(value: object) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(str(v).replace(",", " ") for v in value) + "]"
    text = str(value).replace("\n", " ").replace("\r", " ").strip()
    if text[:1] in "[\"'":
        return '"' + text.replace('"', "'") + '"'
    return text


def render_frontmatter(meta: dict[str, Any], body: str) -> str:
    """Render a frontmatter block the shared parser reads back unchanged.

    Args:
        meta: Ordered field mapping; ``None`` values are omitted.
        body: Markdown body.

    Returns:
        The complete file text.
    """
    lines = [f"{key}: {_yaml_value(value)}" for key, value in meta.items() if value is not None]
    return "---\n" + "\n".join(lines) + "\n---\n\n" + body.rstrip() + "\n"


def clean_body(content: str) -> str:
    """Strip control bytes and clip to the configured entry size.

    Args:
        content: Raw note text.

    Returns:
        Text safe to store.
    """
    content = _CONTROL_CHAR_RE.sub("", content).strip()
    cap = limit("entry_chars")
    if len(content) <= cap:
        return content
    marker = f"\n\n[truncated at {cap} chars]"
    return content[: cap - len(marker)] + marker


def first_sentence(text: str, cap: int = 120) -> str:
    """Return the first sentence or line of ``text`` for an index hook.

    Args:
        text: Note body.
        cap: Maximum length.

    Returns:
        A one-line description.
    """
    line = next((ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")), "")
    sentence = re.split(r"(?<=[.!?。！？])\s*", line, maxsplit=1)[0]
    return sentence[:cap]


@dataclass(frozen=True)
class Note:
    """One note file as read from disk."""

    path: Path
    name: str
    description: str
    kind: str
    body: str
    created_at: datetime
    updated_at: datetime
    source: str
    session_id: str
    sessions: tuple[str, ...]
    inputs: tuple[str, ...]
    symbols: tuple[str, ...]
    meta_tokens: frozenset[str]
    body_tokens: frozenset[str]

    @property
    def user_owned(self) -> bool:
        """Whether the user wrote or edited this note.

        Returns:
            True unless the note says ``source: agent``.
        """
        return self.source != "agent"

    def stale(self, today: date) -> bool:
        """Whether the note is past its kind's shelf life.

        Args:
            today: The date to compare against.

        Returns:
            True when the kind has a shelf life and it has elapsed since the last update.
        """
        days = settings()["shelf_life_days"].get(self.kind)
        return days is not None and self.updated_at.date() + timedelta(days=int(days)) < today


_cache: dict[Path, tuple[int, int, Note]] = {}
_cache_lock = Lock()
# One writer of MEMORY.md at a time inside a process (the API server runs sessions on threads).
_index_lock = Lock()


def _read_note(path: Path) -> Optional[Note]:
    try:
        stat = path.stat()
    except OSError:
        return None
    with _cache_lock:
        hit = _cache.get(path)
    if hit and hit[0] == stat.st_mtime_ns and hit[1] == stat.st_size:
        return hit[2]
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    meta, body = parse_frontmatter(text)
    name = _scalar(meta.get("name")) or path.stem
    description = _scalar(meta.get("description"))
    kind = _scalar(meta.get("kind"))
    note = Note(
        path=path,
        name=name,
        description=description,
        kind=kind if kind in KINDS else "context",
        body=body,
        created_at=_parse_time(meta.get("created_at"), stat.st_mtime),
        updated_at=_parse_time(meta.get("updated_at"), stat.st_mtime),
        source="agent" if _scalar(meta.get("source")) == "agent" else "user",
        session_id=_scalar(meta.get("session_id")),
        sessions=tuple(dict.fromkeys(_as_tuple(meta.get("sessions")) + ((_scalar(meta.get("session_id")),) if meta.get("session_id") else ()))),
        inputs=_as_tuple(meta.get("inputs")),
        symbols=tuple(s.upper() for s in _as_tuple(meta.get("symbols"))),
        meta_tokens=frozenset(tokenize(f"{name} {description} {' '.join(_as_tuple(meta.get('symbols')))}")),
        body_tokens=frozenset(tokenize(body)),
    )
    with _cache_lock:
        _cache[path] = (stat.st_mtime_ns, stat.st_size, note)
    return note


class MemoryStore:
    """Read and write the memory directory.

    Args:
        root: Memory directory; defaults to ``<runtime root>/memory``.
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root or MEMORY_BASE)
        self.notes_dir = self.root / "notes"
        self.theses_dir = self.root / "theses"
        self.journal_dir = self.root / "journal"
        for folder in (self.notes_dir, self.theses_dir, self.journal_dir):
            folder.mkdir(parents=True, exist_ok=True)
        from src.memory.migrate import migrate_legacy

        if migrate_legacy(self):
            self.rebuild_index()

    @property
    def profile_path(self) -> Path:
        """Path of the user's ``USER.md``.

        Returns:
            ``<root>/USER.md``.
        """
        return self.root / "USER.md"

    @property
    def index_path(self) -> Path:
        """Path of the generated ``MEMORY.md``.

        Returns:
            ``<root>/MEMORY.md``.
        """
        return self.root / "MEMORY.md"

    def profile(self) -> str:
        """Return ``USER.md`` clipped to the configured size.

        Returns:
            The profile text, or '' when there is none.
        """
        try:
            text = self.profile_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""
        return text[: limit("profile_chars")]

    def index(self) -> str:
        """Return the index clipped to the configured line count, rebuilt from disk.

        Built from the files rather than read back, so a ``MEMORY.md`` another
        process overwrote with an older listing never reaches the model; the file
        is rewritten when it differs.

        Returns:
            The index text, or '' when there are no notes or theses.
        """
        text = self.rebuild_index()
        lines = text.strip().splitlines()
        if len(lines) <= 2:
            return ""
        return "\n".join(lines[: limit("index_lines")])

    def notes(self) -> list[Note]:
        """Return every note, sorted by file name.

        Returns:
            Readable notes under ``notes/``.
        """
        paths = sorted(self.notes_dir.glob("*.md"))
        live = set(paths)
        with _cache_lock:
            for stale in [p for p in _cache if p.parent == self.notes_dir and p not in live]:
                del _cache[stale]
        return [note for note in map(_read_note, paths) if note is not None]

    def find(self, name: str, kind: Optional[str] = None) -> Optional[Note]:
        """Resolve a note by exact name, then by file stem.

        Args:
            name: Note name or file stem.
            kind: Optional kind to disambiguate a shared name.

        Returns:
            The note, or None.

        Raises:
            ValueError: If the name is shared by notes of several kinds and none was given.
        """
        needle = name.strip()
        if not needle:
            return None
        notes = [n for n in self.notes() if kind is None or n.kind == kind]
        named = [n for n in notes if n.name == needle] or [
            n for n in notes if n.path.stem == needle or n.path.stem.endswith(f"_{needle}")
        ]
        if len(named) > 1:
            raise ValueError(
                f"'{needle}' names {len(named)} notes ({', '.join(n.kind for n in named)}); give its kind"
            )
        return named[0] if named else None

    def note_path(self, name: str, kind: str) -> Path:
        """Return the file a note of this name and kind lives in.

        Args:
            name: Note name.
            kind: One of :data:`KINDS`.

        Returns:
            Path under ``notes/``.
        """
        slug = _SLUG_DISALLOWED_RE.sub("_", name.strip().lower())[:60]
        if not slug.strip("_"):
            slug = (slug + "_" if slug else "") + hashlib.sha256(name.encode("utf-8")).hexdigest()[:6]
        return self.notes_dir / f"{kind}_{slug}.md"

    def save(
        self,
        name: str,
        content: str,
        kind: str,
        *,
        description: str = "",
        symbols: Iterable[str] = (),
        source: str = "agent",
        session_id: str = "",
        inputs: Optional[Iterable[str]] = None,
    ) -> Path:
        """Write a note and rebuild the index.

        Args:
            name: Note name.
            content: Note body.
            kind: One of :data:`KINDS`.
            description: One-line hook for the index; defaults to the body's first sentence.
            symbols: Instruments the note is about.
            source: ``agent`` for model writes, ``user`` for the user's own.
            session_id: Session that wrote it.
            inputs: Tools read before writing; defaults to :data:`turn_inputs`.

        Returns:
            Path of the note file.

        Raises:
            ValueError: If the name, content or kind is invalid.
            MemoryRefused: If the content looks like a secret, or an agent write
                would replace a note the user owns.
        """
        name = name.replace("\n", " ").strip()
        if not name or not content.strip():
            raise ValueError("name and content are required")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of: {', '.join(KINDS)}")
        if source not in SOURCES:
            raise ValueError(f"source must be one of: {', '.join(SOURCES)}")
        reason = find_sensitive(f"{name}\n{description}\n{content}")
        if reason:
            raise MemoryRefused(f"refused: the text contains a {reason}; secrets are never stored in memory")
        path = self.note_path(name, kind)
        existing = _read_note(path) if path.exists() else None
        if existing and existing.user_owned and source == "agent":
            raise MemoryRefused(
                f"'{existing.name}' was written by the user; ask them to change it "
                f"(vibe-trading memory edit \"{existing.name}\")"
            )
        body = clean_body(content)
        now = utc_now()
        sessions = list(existing.sessions) if existing else []
        if session_id and session_id not in sessions:
            sessions.append(session_id)
        text = render_frontmatter(
            {
                "name": name,
                "description": (description.strip() or first_sentence(body) or name)[:200],
                "kind": kind,
                "symbols": sorted({s.strip().upper() for s in symbols if s.strip()}) or None,
                "created_at": _iso(existing.created_at if existing else now),
                "updated_at": _iso(now),
                "source": source,
                "session_id": session_id or None,
                "sessions": sessions or None,
                "inputs": list(turn_inputs.get() if inputs is None else inputs) or None,
            },
            body,
        )
        write_atomic(path, text)
        self.rebuild_index()
        return path

    def forget(self, note: Note, *, by_user: bool = False) -> None:
        """Delete a note and rebuild the index.

        Args:
            note: The note to delete.
            by_user: True when the user asked through the CLI.

        Raises:
            MemoryRefused: If the model asks to delete a note the user owns.
        """
        if note.user_owned and not by_user:
            raise MemoryRefused(
                f"'{note.name}' was written by the user; ask them to remove it "
                f"(vibe-trading memory forget \"{note.name}\")"
            )
        note.path.unlink(missing_ok=True)
        for session in note.sessions:
            self._redact_journal(session[:8])
        self.rebuild_index()

    def _redact_journal(self, session_prefix: str) -> None:
        """Blank the question of every journal line from one session.

        A forgotten note must not survive as the wording of the turn that saved it.

        Args:
            session_prefix: The session id as the journal writes it (8 chars).
        """
        for path in self.journal_dir.glob("*.md"):
            lines = path.read_text(encoding="utf-8").splitlines()
            changed = False
            for i, line in enumerate(lines):
                parts = line[2:].split(" · ") if line.startswith("- ") else []
                if len(parts) > 3 and parts[1] == session_prefix:
                    lines[i] = "- " + " · ".join(parts[:3] + [FORGOTTEN])
                    changed = True
            if changed:
                write_atomic(path, "\n".join(lines) + "\n")

    def mark_user_owned(self, path: Path) -> None:
        """Stamp a note the user edited as theirs.

        Args:
            path: Note file the user just edited.
        """
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        meta["source"] = "user"
        meta["updated_at"] = _iso(utc_now())
        write_atomic(path, render_frontmatter(meta, body))
        self.rebuild_index()

    def rebuild_index(self) -> str:
        """Regenerate ``MEMORY.md`` from the notes and theses on disk.

        Returns:
            The index text.
        """
        from src.memory.theses import list_theses

        lines = ["# Memory index", ""]
        for note in self.notes():
            lines.append(
                f"- [{note.name}](notes/{note.path.name}) — {note.description} "
                f"· {note.kind} · {note.updated_at.date().isoformat()} · {note.source}"
            )
        theses = list_theses(self)
        if theses:
            lines += ["", "## Theses", ""]
            lines += [thesis.index_line() for thesis in theses]
        text = "\n".join(lines) + "\n"
        with _index_lock:
            try:
                current = self.index_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                current = None
            if current != text:
                write_atomic(self.index_path, text)
        return text


def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a temporary file and ``os.replace``.

    Args:
        path: Destination.
        text: Full file content.
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
