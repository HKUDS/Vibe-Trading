"""Authenticated report outputs of successful writes in a single chat turn."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from pathlib import Path

from src.session.input_rules import SAFE_ID_RE
from src.tools.redaction import is_sensitive_arg, redact_internal_paths, redact_text

_LIMIT = 4 * 1024 * 1024


def _file_output(run, item):
    receipt = json.loads(item["content"])
    if receipt.get("status") != "ok" or receipt.get("error"):
        return
    requested = Path(receipt["requested_path"])
    if requested.suffix.lower() not in {".csv", ".md", ".pdf"} or ".." in requested.parts:
        return
    rel = requested.relative_to(run) if requested.is_absolute() else requested
    if is_sensitive_arg(rel.stem) or any(
        p.startswith(".") or is_sensitive_arg(p) or re.search(r"[\x00-\x1f\\:]", p) for p in rel.parts
    ):
        return
    path = run / rel
    if path.resolve(strict=True) != path or not path.is_file() or Path(receipt["path"]) != path:
        return
    stat = path.stat()
    if stat.st_nlink != 1 or not 0 < stat.st_size == receipt["bytes_written"] <= _LIMIT:
        return
    # Older write receipts lack hashes. Require the exact returned path, size and
    # original write time, then pin the displayed bytes through the download.
    if "output_sha256" not in receipt and not (0 <= item["ts"] - stat.st_mtime <= 5 and stat.st_ctime <= item["ts"]):
        return
    with path.open("rb") as stream:
        if not os.path.samestat(stat, os.fstat(stream.fileno())):
            return
        data = stream.read(_LIMIT + 1)
        if os.fstat(stream.fileno()).st_ctime_ns != stat.st_ctime_ns:
            return
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != stat.st_size or receipt.get("output_sha256", digest) != digest:
        return
    if path.suffix.lower() == ".pdf":
        # Only PDFs that were also staged for authenticated report download.
        # Never resolve a path or a URL in an assistant message.
        from src.tools.report_artifacts import report_path

        staged = report_path(receipt["report_id"])
        if (
            staged is None or staged.name != path.name or receipt.get("filename") != path.name
            or receipt.get("media_type") != "application/pdf" or not data.startswith(b"%PDF-")
            or staged.resolve() != staged or staged.stat().st_nlink != 1
        ):
            return
        with staged.open("rb") as copy:
            if copy.read(_LIMIT + 1) != data:
                return
        return {"filename": path.name, "sha256": digest, "seq": item["seq"]}, data
    text = data.decode("utf-8-sig")
    if "\x00" in text or redact_text(text) != text or redact_internal_paths(text) != text:
        return
    if path.suffix.lower() == ".csv":
        rows = csv.reader(io.StringIO(text), strict=True)
        for i, row in enumerate(rows):
            if not i and any(is_sensitive_arg(field) for field in row):
                return
            for cell in row:
                value = cell.lstrip()
                if value.startswith(("=", "@", "+", "-")) and not re.fullmatch(
                    r"[+-](?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?", value
                ):
                    return
    return {"filename": path.name, "sha256": digest, "seq": item["seq"]}, data


def written_output(service, session_id, item, recorded_dir=None):
    """Return a verified file handle and bytes, or None if the receipt no longer matches.

    Args:
        service: The active session service.
        session_id: Authenticated session being displayed.
        item: Server-owned thread display record.
        recorded_dir: Completed turn directory for CLI conversations without an attempt.
    """
    if item.get("name") not in {"write_file", "edit_file"} or item.get("type") != "tool_result" or item.get("status") != "ok":
        return
    if item.get("name") == "edit_file":
        try:
            if not re.fullmatch(r"[0-9a-f]{64}", json.loads(item["content"]).get("output_sha256", "")):
                return
        except (ValueError, TypeError, KeyError, AttributeError):
            return
    try:
        turn_id = item["turn_id"]
        if not SAFE_ID_RE.fullmatch(turn_id):
            return
        attempt = service.store.get_attempt(session_id, turn_id)
        if attempt and (attempt.session_id != session_id or attempt.attempt_id != turn_id):
            return
        directory = attempt.run_dir if attempt else recorded_dir
        if attempt and not directory and attempt.status == "running":
            runtime = service._active_loops.get(session_id)
            if runtime._conversation.thread.turn_id == turn_id:
                directory = runtime.memory.run_dir
        if not directory:
            return
        run = Path(directory)
        if run.is_symlink() or run.resolve(strict=True).parent != Path(service.runs_dir).resolve(strict=True):
            return
        request = run / "req.json"
        if request.is_symlink() or not request.is_file() or request.stat().st_size > 8 * 1024 * 1024:
            return
        context = json.loads(request.read_bytes())["context"]
        if context["session_id"] != session_id or context["turn_id"] != turn_id:
            return
        return _file_output(run, item)
    except (ValueError, OSError, KeyError, AttributeError, TypeError, RuntimeError, csv.Error):
        return
