"""Verify report manifests and version-pinned run cards."""

from hashlib import sha256
import json
from pathlib import Path


def evidence_json(data: bytes | str, *, parse_constant=None):
    """Decode saved evidence without silently selecting the last of two fields.

    Args:
        data: Original JSON bytes or text from a report, input or receipt.
        parse_constant: Optional handler for legacy non-finite number tokens.

    Returns:
        The decoded value, including the original numeric types.

    Raises:
        ValueError: Invalid JSON or a repeated key at any nesting depth.
    """
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON field in research evidence. Restore the original or rerun.")
        return result

    return json.loads(data, object_pairs_hook=unique, parse_constant=parse_constant)


def _file(root, relative):
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("Invalid evidence path")
    path = root
    for part in relative.split("/"):
        if part in {"", ".", ".."} or ":" in part:
            raise ValueError("Invalid evidence path")
        path = path / part
        if path.is_symlink():
            raise ValueError("Redirected evidence file")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Missing evidence file")
    return path


def _verify(root, relative, expected, size=None):
    from hashlib import file_digest

    path = _file(root, relative)
    if size is not None and (type(size) is not int or size != path.stat().st_size):
        raise ValueError("Evidence file size changed")
    if relative in {"config.json", "snapshot/config.json"}:
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != expected or not isinstance(evidence_json(raw), dict):
            raise ValueError("Invalid strategy configuration")
        return
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Evidence file contents changed")


def check_artifacts(root: Path, card: dict) -> int:
    """Verify the bytes listed in a backtest card without loading entire price panels.

    Args:
        root: Local directory containing the card.
        card: Parsed run card.

    Returns:
        Number of verified files. A legacy card without a manifest returns zero.

    Raises:
        ValueError: An artifact is missing, changed, duplicated or redirected.
    """
    seen = {}
    try:
        entries = card.get("artifacts", [])
        if not isinstance(entries, list):
            raise ValueError
        for entry in entries:
            name = entry["path"]
            if name in seen:
                raise ValueError
            _verify(root, name, entry["sha256"], entry.get("size_bytes"))
            seen[name] = entry["sha256"]
    except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError) as exc:
        raise ValueError("Backtest artifacts missing or changed. Restore the original files or link a new run.") from exc
    return len(seen)


def _document(root, name):
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing project evidence")
    try:
        data = path.read_bytes()
        value = evidence_json(data)
    except (OSError, ValueError) as exc:
        raise ValueError("unreadable project evidence") from exc
    if not isinstance(value, dict):
        raise ValueError("invalid project evidence")
    return value, sha256(data).hexdigest()


def verify_report(path: Path, expected: str) -> dict:
    """Verify the pinned card and its declared files before opening a report.

    Args:
        path: Authorized local run directory.
        expected: SHA-256 of the original card.

    Returns:
        Verified card with the original file hashes.

    Raises:
        ValueError: The directory was redirected or the evidence changed.
    """
    if path.is_symlink():
        raise ValueError("Linked report moved")
    card, digest = _document(path, "run_card.json")
    if digest != expected:
        raise ValueError("Linked report changed. Restore the original or link a new run.")
    check_artifacts(path, card)
    return card
