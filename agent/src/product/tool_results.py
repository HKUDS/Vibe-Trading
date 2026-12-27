"""Classify tool responses and identify archived backtests and write targets."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from pathlib import Path

from src.tools.path_utils import FileRoots, safe_run_dir

# Track archive ownership so replacement removes only the prior archive’s files.
ARCHIVE_MANIFEST = ".archived_backtest.json"

logger = logging.getLogger(__name__)

def parse_tool_payload(result: str) -> dict | None:
    """Decode a structured result while allowing plain text.

    Args:
        result: Tool result text, which may contain a JSON object.

    Returns:
        The decoded object, or None for invalid JSON or any other JSON type.
    """
    try:
        value = json.loads(result)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _failure_code(result: str) -> str:
    """The error code or refusal text for the stop message."""
    payload = parse_tool_payload(result) or {}
    return str(payload.get("error_code") or payload.get("reason") or payload.get("error") or "")[:120]


def _is_tool_success(result: str) -> bool:
    """Return True if the tool result does not look like an error response."""
    try:
        data = json.loads(result)
        if isinstance(data, dict):
            status = str(data.get("status") or "").strip().casefold()
            if status in {"error", "failed", "failure", "cancelled", "canceled"}:
                return False
            if data.get("ok") is False or data.get("success") is False:
                return False
    except (json.JSONDecodeError, TypeError):
        head = (result or "").lstrip()[:160].lower()
        if head.startswith("{") and ('"status": "error"' in head or '"status":"error"' in head):
            return False
    return True


# Recognize plain XML and both ASCII and fullwidth DSML bar spellings.
_FORCED_TEXT_TOOL_CALL_RE = re.compile(
    r"<\s*/?\s*(?:invoke|parameter|tool_calls?|dsml)\b",
    re.IGNORECASE,
)
_DSML_BAR_TOOL_CALL_RE = re.compile(
    r"<\s*/?\s*[|\u2502\uFF5C]{2}\s*(?:dsml|tool_calls?|invoke)\b",
    re.IGNORECASE,
)
# Native call tokens (DeepSeek <｜tool▁calls▁begin｜>, Kimi <|tool_call_begin|>, plain
# <tool_sep>) that reach the text channel when a provider leaves them unparsed.
_NATIVE_TOOL_TOKEN_RE = re.compile(
    r"<\s*[|\uFF5C]?\s*tool[_\u2581](?:calls?(?:[_\u2581]section)?[_\u2581](?:begin|end)"
    r"|call[_\u2581]argument[_\u2581]begin|sep)\b"
    r"|tool\u2581sep",
    re.IGNORECASE,
)


def _looks_like_tool_call_syntax(content: str) -> bool:
    """Detect unparsed provider tool-call markup in an answer.

    The one recognizer for the main agent's final answer and a swarm node's delivery.

    Args:
        content: Answer text to check.

    Returns:
        True when the text holds XML/DSML tool-call tags or native call tokens.
    """
    if not content:
        return False
    return bool(
        _FORCED_TEXT_TOOL_CALL_RE.search(content)
        or _DSML_BAR_TOOL_CALL_RE.search(content)
        or _NATIVE_TOOL_TOKEN_RE.search(content)
    )


# Allow spaces in Windows drive paths and stop at the first .md suffix.
_TARGET_PATH_RE = re.compile(
    r"[A-Za-z]:\\[^<>|?*\x22\x27\r\n]+?\.md\b"
    r"|/[\w./\\-]+\.md\b"
    r"|\b[\w./\\-]+\.md\b"
)
_TARGET_ACTION_RE = re.compile(
    r"update|create|write|add|make|edit|generate|overwrite|append"
    r"|更新|创建|写|添加|修改|生成|建立|编制",
    re.IGNORECASE,
)


_INPUT_LABEL = re.compile(
    r"(?:附件|输入文件|参考文件|原始回执|\b(?:attachment|attached file|input file|source file))"
    r"[\s:：=\x22\x27`]*$", re.IGNORECASE,
)


def _named_target_paths(text: str) -> list[Path]:
    """Return unique .md paths, including Windows absolute paths with spaces."""
    seen: set[str] = set()
    paths: list[Path] = []
    for match in _TARGET_PATH_RE.finditer(text or ""):
        # An attachment reference cannot become a mandatory overwrite merely
        # because another sentence asks for a report (or says "do not write code").
        prefix = text[max(0, match.start() - 80):match.start()]
        label = _INPUT_LABEL.search(prefix)
        if label and not re.search(
            r"(?:update|edit|overwrite|append to|修改|覆盖|更新|追加到)\s*$", prefix[:label.start()], re.IGNORECASE
        ):
            continue
        raw = match.group(0).strip().strip("\x22\x27")
        try:
            p = Path(raw)
        except (ValueError, OSError):
            continue
        if p.suffix != ".md":
            continue
        key = str(p).casefold()
        if key in seen:
            continue
        seen.add(key)
        paths.append(p)
    return paths



def _previously_archived(target: Path, payload: dict) -> set[str]:
    """Limit the previous manifest's deletion candidates to the resolved target."""
    files = payload.get("files")
    if not isinstance(files, list):
        return set()
    root = target.resolve()
    return {
        str(name)
        for name in files
        if isinstance(name, str)
        and (root / name).resolve().is_relative_to(root)
        and (root / name).resolve() != root
    }


def _archive_backtest_result(
    result: str, active_run_dir: str | None, *, roots: FileRoots, source_call_id: str | None = None
) -> bool:
    """Archive a detached backtest after revalidating both paths and pruning only previously copied files."""
    if not active_run_dir:
        return False
    try:
        payload = json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return False
    if not isinstance(payload, dict):
        return False

    source_value = payload.get("run_dir")
    if not source_value:
        return False
    try:
        source = safe_run_dir(str(source_value), roots=roots)
        target = safe_run_dir(str(active_run_dir), roots=roots)
    except ValueError:
        logger.warning("Refusing to archive backtest output from outside the allowed run roots")
        return False
    if source == target or not (source / "artifacts" / "metrics.csv").is_file():
        return False

    target.mkdir(parents=True, exist_ok=True)
    # A run that produced its own backtest is already a report, not a mirror.
    # Keep the detached run independently discoverable by its own ID/variant.
    metrics = target / "artifacts" / "metrics.csv"
    card = target / "run_card.json"
    manifest = target / ARCHIVE_MANIFEST
    if any(path.is_symlink() for path in (manifest, metrics, card, metrics.parent)):
        return False
    try:
        previous = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    except (OSError, ValueError):
        return False
    if not isinstance(previous, dict):
        return False
    previously_archived = _previously_archived(target, previous)
    if metrics.exists() or card.exists():
        if "artifacts/metrics.csv" not in previously_archived:
            return False
        # A native rerun can replace an earlier mirror without clearing its marker.
        for path, field in ((metrics, "metrics_sha256"), (card, "card_sha256")):
            if field in previous and previous[field] != _archive_digest(path):
                return False
    archived: list[str] = []
    for directory in ("artifacts", "code", "logs"):
        source_dir = source / directory
        if source_dir.is_dir():
            shutil.copytree(source_dir, target / directory, dirs_exist_ok=True)
            archived += [
                path.relative_to(source).as_posix()
                for path in source_dir.rglob("*")
                if path.is_file()
            ]
    for stale in previously_archived - set(archived):
        (target / stale).unlink(missing_ok=True)
    for filename in (
        "config.json",
        "design_spec.json",
        "planner_output.json",
        "rag_metadata.json",
        "review_report.json",
        "run_card.json",
        "run_card.md",
        "llm_usage.json",
    ):
        source_file = source / filename
        if source_file.is_file():
            shutil.copy2(source_file, target / filename)
    manifest.write_text(
        json.dumps({
            "source_run": source.name,
            "source_run_dir": str(source.resolve()),
            "source_call_id": source_call_id,
            "files": sorted(archived),
            "metrics_sha256": _archive_digest(metrics),
            "card_sha256": _archive_digest(card),
        }, indent=2),
        encoding="utf-8",
    )
    return metrics.is_file()


def _archive_digest(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
