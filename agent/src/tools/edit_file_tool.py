"""Edit file tool: find-and-replace in workspace files."""

from __future__ import annotations


import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any

from src.tools.tool_errors import status_error, status_error as _error
from src.agent.tools import BaseTool, FileBoundTool
from src.tools.path_utils import _resolve_write_path, safe_run_dir
from src.tools.redaction import is_sensitive_arg, redact_internal_paths, redact_text


def _parent_fd(path: Path, *, create: bool = False) -> int:
    """Open a directory chain without following links; return its owned descriptor."""
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parent.parts[1:]:
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, dir_fd=fd)
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _copy_source(path: Path) -> str:
    """Read a bounded regular text source through its verified directory descriptor."""
    parent = _parent_fd(path)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > 4 * 1024 * 1024:
            raise ValueError("Copy only a regular, unlinked text file up to 4 MiB")
        raw = stream.read(4 * 1024 * 1024 + 1)
        after = os.fstat(stream.fileno())
        if len(raw) != before.st_size or after.st_ctime_ns != before.st_ctime_ns:
            raise ValueError("Source changed; reselect the file")
    text = raw.decode("utf-8")
    if "\x00" in text or redact_text(text) != text:
        raise ValueError("Cannot copy binary or credential-bearing text")
    return text


def _create_copy(path: Path, text: str) -> None:
    """Exclusively create a copy without following parent or target links."""
    parent = _parent_fd(path, create=True)
    try:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode("utf-8"))
    finally:
        os.close(parent)


def _match_positions(content: str, old_text: str) -> int:
    """Count every position where ``old_text`` starts, overlapping ones included.

    ``str.count`` skips a match that overlaps the previous one, so ``"aa"`` in
    ``"aaa"`` counts once although it starts at two offsets. Uniqueness is
    about where the edit could apply, so it is decided on all start offsets.

    Args:
        content: The file text.
        old_text: The non-empty text to find.

    Returns:
        The number of start offsets of ``old_text`` in ``content``.
    """
    count = 0
    start = content.find(old_text)
    while start != -1:
        count += 1
        start = content.find(old_text, start + 1)
    return count


class EditFileTool(FileBoundTool, BaseTool):
    """Replace one exact, unique occurrence of a string in a workspace file."""

    name = "edit_file"
    description = (
        "Replace old_text with new_text in a file. old_text must match exactly once: "
        "if it matches several places the edit is refused and nothing changes, so "
        "include enough surrounding context to make it unique, or pass "
        "replace_all=true to replace every occurrence. Optional output_path creates "
        "an unused same-suffix copy under the same write policy, leaving the source unchanged."
    )
    catalog_summary = "Edit a unique text match; output_path creates a same-suffix copy without retyping the full file."
    is_readonly = False
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path relative to run_dir"},
            "old_text": {
                "type": "string",
                "description": "Exact text to find; must occur exactly once unless replace_all is true",
            },
            "new_text": {"type": "string", "description": "Text to replace with; must differ from old_text"},
            "replace_all": {
                "type": "boolean",
                "description": "Replace every occurrence of old_text instead of requiring a unique match (default false)",
                "default": False,
            },
            "output_path": {"type": "string", "description": "Optional new same-suffix copy; must not exist. Original stays unchanged."},
        },
        "required": ["path", "old_text", "new_text"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        """Perform find-and-replace.

        Args:
            **kwargs: Must include path, old_text, new_text. Optional run_dir and
                replace_all (bool, default False).

        Returns:
            JSON string with the operation result or an error. An ambiguous
            match (more than one occurrence without ``replace_all``) is an
            error that leaves the file untouched.
        """
        if not all(key in kwargs for key in ("path", "old_text", "new_text")):
            return _error("Required: path, old_text and new_text. Supply the exact source text for a unique replacement.")
        file_path = kwargs["path"]
        old_text = kwargs["old_text"]
        new_text = kwargs["new_text"]
        replace_all = kwargs.get("replace_all", False)
        run_dir = kwargs.get("run_dir")
        output_path = kwargs.get("output_path")

        if not isinstance(replace_all, bool):
            return _error("replace_all must be a boolean (true or false)")
        if not isinstance(old_text, str) or not isinstance(new_text, str):
            return _error("old_text and new_text must be strings")
        if old_text == "":
            return _error("old_text must not be empty")
        if old_text == new_text:
            return _error("old_text and new_text are identical; the edit would change nothing")

        try:
            resolved = _resolve_write_path(file_path, run_dir, self.roots)
        except ValueError as exc:
            return status_error(str(exc))

        if not resolved.exists():
            return status_error(f"File not found: {file_path}")

        try:
            target = None
            if output_path is not None:
                if (not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
                        or os.open not in os.supports_dir_fd or os.mkdir not in os.supports_dir_fd):
                    return _error("Safe copy unavailable on this platform: descriptor-relative no-follow access is required. "
                                  "Use write_file for explicitly supplied new text instead; the original was not changed.")
                if not isinstance(output_path, str) or not output_path:
                    return _error("output_path must be a non-empty string")
                target = _resolve_write_path(output_path, run_dir, self.roots)
                if (resolved.name.startswith(".") or target.name.startswith(".") or
                        any(p.name in {".git", ".ssh"} or is_sensitive_arg(p.name)
                            for candidate in (resolved, target) for p in (candidate, *candidate.parents))):
                    return _error("Cannot copy credential-named or protected files")
                for supplied, canonical in ((file_path, resolved), (output_path, target)):
                    lexical = Path(supplied).expanduser()
                    if not lexical.is_absolute():
                        lexical = safe_run_dir(run_dir, roots=self.roots) / lexical if run_dir else Path.cwd() / lexical
                    if lexical.absolute() != canonical:
                        return _error("Copy paths must be canonical, without symbolic links or parent traversal")
                if target == resolved or target.exists():
                    return _error("Choose an unused output_path; no existing file will be overwritten")
                if target.suffix.lower() != resolved.suffix.lower():
                    return _error("output_path must keep the source file suffix")
            # newline="" keeps every line ending as it is on disk: universal
            # newlines would rewrite a whole CRLF file as LF on any edit and
            # make an old_text containing "\r\n" unmatchable.
            if target is not None:
                content = _copy_source(resolved)
            else:
                with resolved.open(encoding="utf-8", newline="") as handle:
                    content = handle.read()
            positions = _match_positions(content, old_text)
            if positions == 0:
                return _error(f"old_text not found in {file_path}")
            if positions > 1 and not replace_all:
                return _error(
                    f"old_text matches {positions} places in {file_path}; the edit was not applied. "
                    "Add surrounding context so old_text matches exactly once, "
                    "or pass replace_all=true to replace every occurrence."
                )
            # replace_all replaces non-overlapping occurrences left to right.
            count = content.count(old_text) if replace_all else 1
            new_content = content.replace(old_text, new_text, count)
            if target is not None:
                if "\x00" in new_content or redact_text(new_content) != new_content:
                    return _error("Cannot create a credential-bearing copy")
                if len(new_content.encode("utf-8")) > 4 * 1024 * 1024:
                    return _error("Corrected copy exceeds the 4 MiB text artifact limit")
                _create_copy(target, new_content)
            else:
                with resolved.open("w", encoding="utf-8", newline="") as handle:
                    handle.write(new_content)
                target = resolved
            return json.dumps(
                {
                    "status": "ok",
                    "path": str(target),
                    "requested_path": str(output_path or file_path),
                    "bytes_written": len(new_content.encode("utf-8")),
                    "output_sha256": hashlib.sha256(new_content.encode("utf-8")).hexdigest(),
                    "copied": output_path is not None,
                    "replacements": count,
                    "message": (
                        "Edit applied successfully"
                        if count == 1
                        else f"Edit applied successfully ({count} occurrences replaced)"
                    ),
                },
                ensure_ascii=False,
            )
        except Exception as exc:
            return status_error(redact_internal_paths(str(exc)))
