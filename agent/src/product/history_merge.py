"""Build an offline third copy of two histories without changing either source.

Only conversation history, memory and its research dependencies are eligible.
Runtime configuration, credentials, executable jobs and live trading state are
never copied. Conflicting memories stay outside recall until a person resolves
them. Source directories must be quiescent for both preview and apply.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any


_TREES = ("sessions", "memory", "runs", "uploads", "projects")
_MANIFEST = "history-merge.json"
_SID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_PRIVATE = re.compile(
    r"(?i)(?:^\.env(?:\.|$)|^(?:credentials?|secrets?|tokens?|passwords?)(?:[._-]|$)|\.(?:pem|p12|pfx|key)$)"
)
_DERIVED = {"MEMORY.md", "index.db", "index.db-wal", "index.db-shm"}
_TRANSIENT = {".service.lock", ".thread.lock", ".thread-migration.lock", ".lock"}


class HistoryMergeError(ValueError):
    """The history cannot be copied safely without a source-side change."""


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise HistoryMergeError(f"Unreadable JSON record: {path.name}") from exc


def _hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def _digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _scan_error(error: OSError) -> None:
    raise error


def _scan(root: Path) -> dict[str, str]:
    result = {}
    for tree in _TREES:
        start = root / tree
        if not start.exists() and not start.is_symlink():
            continue
        if start.is_symlink() or not start.is_dir():
            raise HistoryMergeError(f"Invalid history directory: {tree}")
        for directory, folders, files in os.walk(start, followlinks=False, onerror=_scan_error):
            parent = Path(directory)
            if parent.is_symlink() or not parent.is_dir():
                raise HistoryMergeError(f"Symlink or invalid history directory: {parent.relative_to(root)}")
            for name in folders + files:
                path = parent / name
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                    raise HistoryMergeError(f"Unsupported history entry: {path.relative_to(root)}")
            for name in files:
                if name in _TRANSIENT or name.startswith(".migration-"):
                    continue
                result[(parent / name).relative_to(root).as_posix()] = _hash(parent / name)
    return result


@contextmanager
def _source_lock(root: Path):
    # Existing services use an exclusive flock. Do not create a lock or write
    # even an empty byte into either input during preview.
    path = root / "sessions" / ".service.lock"
    if not path.exists():
        yield
        return
    if path.is_symlink():
        raise HistoryMergeError("Session lock cannot be a symbolic link")
    from src.session.runtime_lock import fcntl, msvcrt

    with path.open("rb") as handle:
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            elif msvcrt is not None:  # pragma: no cover - Windows
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover
                raise HistoryMergeError("No supported source lock on this platform")
        except OSError as exc:
            raise HistoryMergeError("Stop the service using this history before merging") from exc
        yield


def _eligible(relative: str) -> bool:
    parts = Path(relative).parts
    if any(_PRIVATE.search(part) for part in parts):
        return False
    if parts[0] == "memory":
        return parts[-1] not in _DERIVED and parts[-1].endswith(".md")
    if parts[0] == "projects":
        return len(parts) > 2 and parts[1].startswith("prj_") and Path(parts[-1]).suffix in {".md", ".json", ".jsonl"}
    if parts[0] == "sessions":
        if len(parts) > 3 and parts[2] == "workspace":
            return not any(part.startswith(".") for part in parts[3:])
        if len(parts) == 3:
            return parts[-1] in {
                "session.json",
                "thread.jsonl",
                "thread_migration.json",
                "messages.jsonl",
                "pending_inputs.json",
            }
        return len(parts) == 5 and parts[2] == "attempts" and parts[-1] in {"attempt.json", "partial_response.json"}
    return parts[0] in {"runs", "uploads"} and not any(part.startswith(".") for part in parts[1:])


def _sessions(root: Path, files: dict[str, str], blockers: list[dict]) -> dict[str, str]:
    from src.session.models import Session
    from src.session.thread import ThreadLog

    groups: dict[str, dict[str, str]] = {}
    for relative, digest in files.items():
        parts = Path(relative).parts
        if parts[0] != "sessions" or len(parts) < 3:
            continue
        groups.setdefault(parts[1], {})[Path(*parts[2:]).as_posix()] = digest
    result = {}
    for sid, members in sorted(groups.items()):
        if not _SID.fullmatch(sid) or "session.json" not in members:
            raise HistoryMergeError(f"Invalid session folder: {sid}")
        path = root / "sessions" / sid
        try:
            session = Session.from_dict(_json(path / "session.json"))
        except (TypeError, KeyError, ValueError) as exc:
            raise HistoryMergeError(f"Invalid session metadata: {sid}") from exc
        if session.session_id != sid:
            raise HistoryMergeError(f"Session ID does not match folder: {sid}")
        for name in members:
            if name.endswith("/attempt.json"):
                attempt = _json(path / name)
                if not isinstance(attempt, dict):
                    raise HistoryMergeError(f"Invalid attempt record in session: {sid}")
                if attempt.get("status") in {"pending", "running"}:
                    blockers.append({"kind": "unfinished_attempt", "session_id": sid})
        pending = path / "pending_inputs.json"
        if pending.exists():
            queue = _json(pending)
            if not isinstance(queue, dict) or queue.get("inputs") or queue.get("items"):
                blockers.append({"kind": "queued_inputs", "session_id": sid})
        if "thread.jsonl" in members:
            try:
                log = ThreadLog(path / "thread.jsonl")
                log.read(strict=True)
                if log.open_turns():
                    blockers.append({"kind": "unfinished_turn", "session_id": sid})
            except ValueError as exc:
                raise HistoryMergeError(f"Invalid conversation thread: {sid}") from exc
        result[sid] = _digest(members)
    return result


def _relocate(value: Any, ids: dict[str, str], source: Path, output: Path, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: _relocate(v, ids, source, output, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_relocate(v, ids, source, output, key) for v in value]
    if not isinstance(value, str):
        return value
    if key in {"session_id", "forked_from_session_id", "parent_session_id", "sessions"}:
        value = ids.get(value, value)
    # Transcripts contain links and serialized tool results as well as typed
    # path fields. Rewrite only paths below the copied runtime subdirectories.
    if f"{source}/sessions/" in value:
        for old, new in ids.items():
            if old != new:
                value = value.replace(f"{source}/sessions/{old}/", f"{output}/sessions/{new}/")
    for name in _TREES:
        value = value.replace(f"{source}/{name}/", f"{output}/{name}/")
    return value


def _put(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("xb") as handle:
        handle.write(content)
    path.chmod(0o600)


def _write_record(path: Path, source: Path, output: Path, ids: dict[str, str]) -> bytes:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        record = _relocate(json.loads(text), ids, source, output)
        if path.name == "session.json":
            from src.tools.redaction import redact_payload

            record["config"] = redact_payload(record.get("config", {}))
        return (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode()
    if path.suffix == ".jsonl":
        return "".join(
            json.dumps(_relocate(json.loads(line), ids, source, output), ensure_ascii=False) + "\n"
            for line in text.splitlines()
            if line.strip()
        ).encode()
    return text.encode()


def _memory_key(root: Path, relative: str) -> tuple[str, str] | None:
    from src.product.resources.frontmatter import parse_frontmatter

    parts = Path(relative).parts
    if len(parts) not in {2, 3} or (
        len(parts) == 3 and parts[1] not in {"notes", "theses", "user", "feedback", "project", "reference"}
    ):
        return None
    if parts[-1] in {"USER.md", "MEMORY.md"}:
        return None
    meta, _ = parse_frontmatter((root / relative).read_text(encoding="utf-8"))
    if parts[1] == "theses":
        return ("thesis", str(meta.get("symbol") or Path(relative).stem).upper())
    legacy_kind = {"user": "preference", "feedback": "rule", "project": "context", "reference": "fact"}
    kind = meta.get("kind") or legacy_kind.get(str(meta.get("type") or parts[1]), "context")
    return (str(kind), str(meta.get("name") or Path(relative).stem))


def _memory_record(path: Path, source: Path, output: Path, ids: dict[str, str]) -> bytes:
    from src.memory.store import render_frontmatter
    from src.product.resources.frontmatter import parse_frontmatter

    text = path.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(text)
    if not meta:
        return text.encode()
    return render_frontmatter(_relocate(meta, ids, source, output), body).encode()


def _rebuild(root: Path) -> None:
    from src.memory.store import MemoryStore
    from src.session.search import SessionSearchIndex
    from src.session.store import SessionStore

    MemoryStore(root / "memory").rebuild_index()
    store = SessionStore(root / "sessions")
    index = SessionSearchIndex(root / "sessions.db")
    try:
        for session in store.list_sessions(limit=1_000_000, archived=None):
            try:
                ts = datetime.fromisoformat(session.created_at.replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = 0.0
            index.index_session(session.session_id, session.title, ts)
            for message in store.get_messages(session.session_id, limit=None):
                index.index_message(session.session_id, message.role, message.content)
    finally:
        index.close()
    if (root / "projects").exists():
        from src.projects.store import ProjectStore

        projects = ProjectStore(root / "projects")
        try:
            projects.rebuild_index()
        finally:
            projects.close()


def merge_history(primary: Path, incoming: Path, output: Path, *, dry_run: bool = True) -> dict:
    """Preview or create one merged runtime history in a new directory.

    Args:
        primary: Quiescent runtime root whose conflicting memories remain active.
        incoming: Second quiescent runtime root to incorporate.
        output: New runtime root, outside both inputs and their parents.
        dry_run: Inspect only. False writes a third copy and rebuilt indices.

    Returns:
        JSON-compatible counts, ID mapping, conflicts, blockers and limitations.
        A ready result may still need manual memory conflict decisions. Conflicting
        versions are retained under merge-conflicts and excluded from recall.

    Raises:
        HistoryMergeError: Paths, source records or prior output are unsafe.
        OSError: A source cannot be read or the new copy cannot be written.
    """
    roots = [Path(p).expanduser().absolute() for p in (primary, incoming, output)]
    if any(p.is_symlink() or p.resolve() != p for p in roots):
        raise HistoryMergeError("Use canonical, non-symlink runtime paths")
    primary, incoming, output = roots
    if not primary.is_dir() or not incoming.is_dir():
        raise HistoryMergeError("Both input runtime roots must exist")
    if any(
        a == b or a in b.parents or b in a.parents
        for a, b in ((primary, incoming), (primary, output), (incoming, output))
    ):
        raise HistoryMergeError("Inputs and output must be distinct, non-overlapping directories")
    with ExitStack() as locks:
        locks.enter_context(_source_lock(primary))
        locks.enter_context(_source_lock(incoming))
        return _merge(primary, incoming, output, dry_run=dry_run)


def _merge(primary: Path, incoming: Path, output: Path, *, dry_run: bool) -> dict:
    snapshots = [_scan(root) for root in (primary, incoming)]
    report: dict = {
        "version": 1,
        "dry_run": dry_run,
        "created": False,
        "output": str(output),
        "ready": True,
        "counts": {"sessions": 0, "duplicates": 0, "forked_sessions": 0, "memory_conflicts": 0, "files": 0},
        "conflicts": [],
        "blockers": [],
        "warnings": [],
        "session_ids": {"primary": {}, "incoming": {}},
        "source_fingerprints": [_digest(files) for files in snapshots],
        "limitations": [
            "Offline snapshot only. Stop both writers before applying.",
            "Conflicting memory versions require review before use.",
            "Credentials, live state, jobs and runtime settings are excluded.",
            "External workspace paths must be moved separately.",
            "A missing note has no deletion tombstone. Review imported notes before activation.",
        ],
    }
    sessions = [_sessions(root, files, report["blockers"]) for root, files in zip((primary, incoming), snapshots)]
    used = set(sessions[0]) | set(sessions[1])
    for sid in sessions[0]:
        report["session_ids"]["primary"][sid] = sid
    for sid, digest in sessions[1].items():
        target = sid
        if sid in sessions[0]:
            if sessions[0][sid] == digest:
                report["counts"]["duplicates"] += 1
            else:
                target = hashlib.sha256(f"history-merge:{sid}:{digest}".encode()).hexdigest()[:12]
                if target in used:
                    raise HistoryMergeError("Derived session ID collides with an existing record")
                used.add(target)
                report["counts"]["forked_sessions"] += 1
                report["conflicts"].append({"kind": "session_fork", "session_id": sid, "preserved_as": target})
        report["session_ids"]["incoming"][sid] = target
    report["counts"]["sessions"] = len(
        set(report["session_ids"]["primary"].values()) | set(report["session_ids"]["incoming"].values())
    )
    plan: dict[str, tuple[int, str]] = {}
    memories: dict[tuple[str, str], str] = {}
    for origin, files in enumerate(snapshots):
        ids = report["session_ids"]["incoming" if origin else "primary"]
        for rel, digest in sorted(files.items()):
            if not _eligible(rel):
                if Path(rel).name not in _DERIVED and not Path(rel).name.endswith((".db-wal", ".db-shm")):
                    report["warnings"].append({"kind": "excluded", "path": rel, "source": origin})
                continue
            parts = Path(rel).parts
            dest = Path(*parts)
            if parts[0] == "sessions":
                dest = Path("sessions", ids[parts[1]], *parts[2:])
            target = dest.as_posix()
            memory_key = _memory_key((primary, incoming)[origin], rel) if parts[0] == "memory" else None
            if memory_key is not None and memory_key in memories and memories[memory_key] != target:
                old_origin, old_rel = plan[memories[memory_key]]
                if snapshots[old_origin][old_rel] == digest:
                    continue
                target = (Path("merge-conflicts", "incoming" if origin else "primary", rel)).as_posix()
                report["counts"]["memory_conflicts"] += 1
                report["conflicts"].append({"kind": "memory", "path": rel, "preserved_as": target, "active": "primary"})
            if target in plan:
                old_origin, old_rel = plan[target]
                if snapshots[old_origin][old_rel] == digest:
                    continue
                if parts[0] == "memory" and parts[1] == "journal":
                    # Journals are append-only observations. Exact lines dedup
                    # during materialization, with their original timestamps.
                    pass
                elif parts[0] == "memory":
                    target = (Path("merge-conflicts", "incoming", rel)).as_posix()
                    report["counts"]["memory_conflicts"] += 1
                    report["conflicts"].append(
                        {"kind": "memory", "path": rel, "preserved_as": target, "active": "primary"}
                    )
                else:
                    report["blockers"].append({"kind": "dependency_collision", "path": rel})
                    continue
            plan[target] = (origin, rel)
            if memory_key is not None:
                memories.setdefault(memory_key, target)
    # A hash-bound project revision cannot be silently rewritten to refer to a
    # renamed session. Preserve its source, and require an explicit resolution.
    for rel, (origin, src) in plan.items():
        if rel.startswith("projects/") and origin:
            mappings = report["session_ids"]["incoming"]
            if any(old != new and old in (incoming / src).read_text(encoding="utf-8") for old, new in mappings.items()):
                report["blockers"].append({"kind": "project_session_reference", "path": src})
    # Idea IDs are globally unique across projects, even in different folders.
    project_ids: dict[str, str] = {}
    for rel in plan:
        parts = Path(rel).parts
        if parts[0] == "projects" and "ideas" in parts and rel.endswith(".md"):
            if Path(rel).stem in project_ids and project_ids[Path(rel).stem] != parts[1]:
                report["blockers"].append({"kind": "project_idea_id_collision", "path": rel})
            project_ids[Path(rel).stem] = parts[1]
        if parts[0] == "projects" and len(parts) >= 5 and parts[2] == "notes":
            if parts[3] in project_ids and project_ids[parts[3]] != parts[1]:
                report["blockers"].append({"kind": "project_note_id_collision", "path": rel})
            project_ids[parts[3]] = parts[1]
        if parts[0] == "projects" and parts[-1] == "links.jsonl":
            origin, source_rel = plan[rel]
            for line in ((primary, incoming)[origin] / source_rel).read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    edge_id = json.loads(line).get("edge_id")
                except (ValueError, AttributeError) as exc:
                    raise HistoryMergeError(f"Invalid project links: {rel}") from exc
                if edge_id:
                    if edge_id in project_ids and project_ids[edge_id] != parts[1]:
                        report["blockers"].append({"kind": "project_edge_id_collision", "path": rel})
                    project_ids[edge_id] = parts[1]
    report["counts"]["files"] = len(plan)
    report["ready"] = not report["blockers"]
    if output.exists():
        marker = output / _MANIFEST
        if output.is_symlink():
            raise HistoryMergeError("Output cannot be a symbolic link")
        prior = _json(marker) if marker.is_file() and not marker.is_symlink() else {}
        if (
            not isinstance(prior, dict)
            or prior.get("source_fingerprints") != report["source_fingerprints"]
            or prior.get("output_fingerprint") != _digest(_scan(output))
        ):
            raise HistoryMergeError("Output already exists. Choose a fresh output directory")
        report["already_merged"] = True
        return report
    if dry_run or not report["ready"]:
        return report
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".history-merge-", dir=output.parent) as temporary:
        stage = Path(temporary) / "runtime"
        stage.mkdir(mode=0o700)
        for target, (origin, rel) in plan.items():
            source = (primary, incoming)[origin]
            ids = report["session_ids"]["incoming" if origin else "primary"]
            source_file = source / rel
            content = source_file.read_bytes()
            if target.startswith("sessions/") and Path(target).parts[2] != "workspace":
                content = _write_record(source_file, source, output, ids)
            elif rel.startswith("memory/journal/"):
                # Remap only the incoming journal's session column. The primary
                # journal can contain the same ID for a different conversation.
                lines = []
                if origin and rel in snapshots[0]:
                    lines.extend(
                        _relocate(line, {}, primary, output)
                        for line in (primary / rel).read_text(encoding="utf-8").splitlines()
                    )
                prefixes = {old[:8]: new[:8] for old, new in ids.items() if old != new}
                for line in content.decode("utf-8").splitlines():
                    fields = line.split(" · ", 2)
                    if len(fields) == 3:
                        fields[1] = prefixes.get(fields[1], fields[1])
                    lines.append(_relocate(" · ".join(fields), ids, source, output))
                content = ("\n".join(dict.fromkeys(lines)) + "\n").encode()
            elif target.startswith("memory/"):
                content = _memory_record(source_file, source, output, ids)
            _put(stage / target, content)
        _rebuild(stage)
        if snapshots != [_scan(root) for root in (primary, incoming)]:
            raise HistoryMergeError("Source changed during merge. Stop writers and retry")
        report["created"] = True
        manifest = {**report, "output_fingerprint": _digest(_scan(stage))}
        _put(stage / _MANIFEST, (json.dumps(manifest, indent=2) + "\n").encode())
        output.mkdir(mode=0o700)
        try:
            os.rename(stage, output)
        except OSError:
            # Only remove the empty destination reserved by this call.
            if not any(output.iterdir()):
                output.rmdir()
            raise
    return report
