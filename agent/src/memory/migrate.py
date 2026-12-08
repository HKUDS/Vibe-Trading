"""Move notes from the pre-2026-12-09 layouts into ``notes/``.

Before, notes lived flat in the memory directory (``<type>_<slug>.md``) or,
under ``VT_MEMORY_HIERARCHY``, in ``user/ feedback/ project/ reference/``.
Each is copied to ``archive/pre-20261209/`` first, rewritten with the new
frontmatter, then removed. A file the old ``remember`` tool wrote (it always
stamped ``quality_score``) becomes ``source: agent``; anything else was
written by hand and becomes the user's. Running it twice does nothing.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
from typing import TYPE_CHECKING

from src.product.resources.frontmatter import parse_frontmatter

if TYPE_CHECKING:
    from src.memory.store import MemoryStore

logger = logging.getLogger(__name__)

LEGACY_KIND = {"user": "preference", "feedback": "rule", "project": "context", "reference": "fact"}
_KEEP = {"MEMORY.md", "USER.md"}


def migrate_legacy(store: "MemoryStore") -> int:
    """Migrate every legacy note found under ``store.root``.

    Args:
        store: Memory store whose directory is scanned.

    Returns:
        Number of notes migrated.
    """
    from src.memory.store import clean_body, first_sentence, render_frontmatter, write_atomic

    legacy = [p for p in store.root.glob("*.md") if p.name not in _KEEP]
    for folder in LEGACY_KIND:
        legacy += sorted((store.root / folder).glob("*.md"))
    if not legacy:
        return 0
    archive = store.root / "archive" / "pre-20261209"
    moved = 0
    for path in legacy:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            logger.warning("memory migration skipped unreadable %s", path)
            continue
        relative = path.relative_to(store.root)
        backup = archive / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            shutil.copy2(path, backup)
        meta, body = parse_frontmatter(text)
        legacy_type = str(meta.get("type") or (path.parent.name if path.parent != store.root else "project"))
        kind = LEGACY_KIND.get(legacy_type, "context")
        name = str(meta.get("name") or path.stem).replace("\n", " ").strip()
        description = str(meta.get("description") or "")
        if not description or description == name:
            description = first_sentence(body) or name
        target = store.note_path(name, kind)
        if target.exists():
            digest = hashlib.sha256(str(relative).encode("utf-8")).hexdigest()[:6]
            target = target.with_name(f"{target.stem}_{digest}.md")
        write_atomic(
            target,
            render_frontmatter(
                {
                    "name": name,
                    "description": description,
                    "kind": kind,
                    "created_at": meta.get("created_at"),
                    "updated_at": meta.get("updated_at"),
                    "source": "agent" if "quality_score" in meta else "user",
                },
                clean_body(body),
            ),
        )
        path.unlink()
        moved += 1
    for folder in LEGACY_KIND:
        try:
            (store.root / folder).rmdir()
        except OSError:
            pass
    logger.info("memory: migrated %d legacy note(s); originals in %s", moved, archive)
    return moved
