"""Copy immutable research artifacts between explicitly connected Desk roles."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterable, Mapping
from hashlib import sha256
from pathlib import Path, PurePosixPath

from src.config.accessor import get_env_config
from src.tools.path_utils import is_runtime_path
from src.tools.redaction import redact_tool_result

_PRIVATE = frozenset({"thread.jsonl", "req.json", "state.json", "llm_usage.json", "run_manifest.json",
                      "workspace-writes.json", "identity_evidence.json"})


def _relative(value: str, *, wildcard: bool = False, trusted: bool = False) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or "\x00" in value:
        raise ValueError("Handoff paths must be nonempty relative paths")
    path = PurePosixPath(value)
    if str(path) != value or value == "." or path.is_absolute() or any(part in {"..", "~"} for part in path.parts):
        raise ValueError("Handoff path escapes its workspace")
    if ("*" in value and not (wildcard and value == "*")) or any(c in value for c in "?[]"):
        raise ValueError("Only the whole-file selection '*' is supported")
    if not trusted and (path.name in _PRIVATE or any(part.startswith(".") for part in path.parts)):
        raise ValueError("Runtime state cannot be passed as a research artifact")
    return path


def _inside(root: Path, relative: str, *, exists: bool = False, trusted: bool = False) -> Path:
    path = _relative(relative, trusted=trusted)
    target = root
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError("Handoff paths cannot contain symbolic links")
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Handoff path escapes its workspace")
    if exists and not target.is_file():
        raise ValueError("Handoff source must be a regular file")
    return target


def _bytes(path: Path, maximum: int) -> bytes:
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
        raise ValueError("Handoffs require a regular file without hard links")
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(meta, before) or before.st_nlink != 1:
            raise ValueError("Handoff source changed before transfer")
        if before.st_size > maximum:
            raise ValueError("Handoff exceeds the file transfer budget")
        data = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    if len(data) > maximum or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise ValueError("Handoff source changed during transfer")
    try:
        if redact_tool_result(data.decode("utf-8"), preserve_format=True).encode("utf-8") != data:
            raise ValueError("Handoff artifact contains credentials")
    except UnicodeDecodeError:
        pass
    return data


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            raise ValueError("Handoff would overwrite an existing changed artifact")


def _archive(work: Path) -> Path:
    if work.is_symlink() or not work.is_dir():
        raise ValueError("Handoff workspace must be a regular directory")
    root = work.parent / ".handoffs"
    if root.is_symlink():
        raise ValueError("Handoff archive cannot be a symbolic link")
    return root


def _execution_outputs(work: Path, records: Iterable, maximum: int) -> dict[str, list[tuple[bytes, dict]]]:
    outputs: dict[str, list[tuple[bytes, dict]]] = {}
    for record in records:
        ref = getattr(record, "execution_receipt", None)
        if ref is None or ref.node_id != work.name:
            continue
        relative = Path(ref.locator)
        run = work.parent.parent
        receipt_path = _inside(run, str(relative), exists=True)
        if not receipt_path.resolve().is_relative_to((work / "compute/receipts").resolve()):
            raise ValueError("Execution receipt belongs to another role")
        raw = _bytes(receipt_path, maximum)
        if sha256(raw).hexdigest() != ref.content_hash:
            raise ValueError("Execution receipt changed after verification")
        receipt = json.loads(raw)
        from .ledger import _computation_binding

        if receipt.get("status") != "ok" or receipt.get("evidence") != _computation_binding(record, ref.snapshot_id):
            raise ValueError("Execution receipt lacks its evidence binding")
        for name, digest in receipt["outputs"].items():
            data = _bytes(_inside(receipt_path.parent, name, exists=True), maximum)
            if sha256(data).hexdigest() != digest:
                raise ValueError("Computation artifact differs from its receipt")
            proof = {"kind": "computation", "path": str(receipt_path.relative_to(run)), "sha256": ref.content_hash,
                     "evidence_id": record.evidence_id, "snapshot_id": ref.snapshot_id,
                     "output_path": name, "output_sha256": digest}
            outputs.setdefault(name, []).append((data, proof))
    return outputs


def _script_outputs(work: Path, maximum: int) -> dict[str, dict]:
    """Bind script-produced bytes to a successful host-recorded tool result."""
    thread = work / "thread.jsonl"
    if not thread.is_file() or thread.is_symlink():
        return {}
    raw = _bytes(thread, maximum)
    rows = [json.loads(line) for line in raw.splitlines()]
    calls, outputs = {}, {}
    for item in rows:
        if item.get("type") == "assistant":
            for call in item.get("tool_calls") or []:
                calls[(item.get("turn_id"), call["id"])] = call.get("function", {})
        if item.get("type") != "tool_result" or item.get("status") != "ok":
            continue
        key = (item.get("turn_id"), item.get("tool_call_id"))
        call = calls.get(key, {})
        if call.get("name") != "bash":
            continue
        try:
            content = item.get("content", "")
            if content.startswith("[E") and "\n" in content:
                content = content.split("\n", 1)[1]
            result = json.loads(content)
        except (TypeError, ValueError):
            continue
        if not isinstance(result, dict) or result.get("status") != "ok" or result.get("exit_code", 0) != 0:
            continue
        for entry in result.get("artifacts") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                continue
            path, digest = entry["path"], entry.get("sha256")
            try:
                data = _bytes(_inside(work, path, exists=True), maximum)
            except (ValueError, OSError):
                continue
            if sha256(data).hexdigest() != digest:
                continue
            outputs[path] = {"kind": "tool_result", "path": str(thread.relative_to(work.parent.parent)),
                             "sha256": sha256(raw).hexdigest(), "call_id": key[1],
                             "output_path": path, "output_sha256": digest}
    return outputs


def export_handoffs(work: Path, *, records: Iterable = ()) -> list[dict]:
    """Seal the completed attempt's artifacts outside its writable workspace.

    Args:
        work: Attempt workspace at ``run/nodes/<attempt>``.
        records: Visible evidence records containing genuine computation receipts.

    Returns:
        File metadata with content hashes, immutable archive paths and optional receipts.

    Raises:
        ValueError: A file escapes, changed, contains secrets or lacks valid execution provenance.
        OSError: A snapshot cannot be read or published.
    """
    archive = _archive(work)
    index = archive / (work.name + ".json")
    if index.exists():
        if index.is_symlink():
            raise ValueError("Handoff index cannot be a symbolic link")
        return json.loads(index.read_text())["files"]
    cap = maximum = get_env_config().swarm.swarm_handoff_max_file_bytes
    candidate: dict[str, tuple[bytes, dict | None]] = {}
    delivery_index = archive / (work.name + ".inputs.json")
    received = {}
    if delivery_index.exists():
        received = {item["path"]: item["sha256"] for item in json.loads(_bytes(delivery_index, maximum))}
    scripts = _script_outputs(work, maximum)
    for name, variants in _execution_outputs(work, records, maximum).items():
        unique = {(sha256(data).hexdigest(), proof["sha256"]): (data, proof) for data, proof in variants}
        if len(unique) == 1:
            candidate[name] = next(iter(unique.values()))
        for data, proof in variants:
            relative = str(PurePosixPath("computations") / proof["sha256"] / name)
            candidate[relative] = (data, proof)
    for path in sorted(work.rglob("*")):
        relative = path.relative_to(work).as_posix()
        if path.is_dir() or path.is_symlink() or path.name in _PRIVATE or is_runtime_path(relative) or relative.startswith("compute/"):
            continue
        try:
            _relative(relative)
        except ValueError:
            continue
        data = _bytes(_inside(work, relative, exists=True), maximum)
        # An unchanged input remains its producer's artifact. Do not attribute
        # it to this role or forward it through unrelated wildcard edges.
        if received.get(relative) == sha256(data).hexdigest() and relative not in scripts:
            continue
        if relative in candidate and candidate[relative][0] != data:
            raise ValueError("Authored file conflicts with a computation artifact of the same name")
        candidate.setdefault(relative, (data, scripts.get(relative)))
    files = []
    stored = set()
    for name, (data, proof) in sorted(candidate.items()):
        digest = sha256(data).hexdigest()
        if digest not in stored:
            if len(data) > maximum:
                raise ValueError(f"Handoff artifacts exceed {cap} bytes")
            maximum -= len(data)
            stored.add(digest)
        target = _inside(archive, f"{work.name}/{digest}/{PurePosixPath(name).name}")
        _write(target, data)
        files.append({"path": name, "archive": str(target.relative_to(archive)), "sha256": digest,
                      "size": len(data), "execution": proof})
    _write(index, json.dumps({"version": 1, "attempt_id": work.name, "files": files}, sort_keys=True).encode())
    return files


def deliver_handoffs(run_dir: Path, work: Path, handoffs: tuple[dict, ...], previous: Mapping) -> list[dict]:
    """Copy selected upstream artifacts after verifying the producer's sealed snapshot.

    Args:
        run_dir: Research run containing the source attempt directories.
        work: New consumer's confined writable workspace.
        handoffs: Explicit source step, path, destination and receipt requirement.
        previous: Current producer attempts keyed by playbook step ID.

    Returns:
        Delivered file references. Files remain authored or computed artifacts, never observations.

    Raises:
        ValueError: A producer is incomplete, bytes changed, paths escape or receipt proof is absent.
        OSError: An artifact or sealed snapshot cannot be read.
    """
    archive = _archive(work)
    if work.parent.resolve() != (run_dir / "nodes").resolve():
        raise ValueError("Consumer workspace belongs to a different run")
    remaining = get_env_config().swarm.swarm_handoff_max_file_bytes
    delivery_index = archive / (work.name + ".inputs.json")
    if delivery_index.is_symlink():
        raise ValueError("Handoff delivery metadata cannot be a symbolic link")
    old_deliveries = json.loads(delivery_index.read_bytes()) if delivery_index.exists() else []
    old_by_path = {entry["path"]: entry for entry in old_deliveries}
    delivered = []
    for binding in handoffs:
        producer = previous.get(binding["source"], {})
        if producer.get("status") != "complete":
            raise ValueError("The artifact producer has not completed")
        attempt = producer.get("attempt_id")
        if not isinstance(attempt, str) or Path(attempt).name != attempt or attempt in {".", ".."}:
            raise ValueError("Invalid producer attempt identity")
        index = _inside(archive, attempt + ".json", exists=True)
        manifest = json.loads(_bytes(index, get_env_config().swarm.swarm_handoff_max_file_bytes))
        if manifest.get("attempt_id") != attempt:
            raise ValueError("Artifact snapshot belongs to another attempt")
        if "artifacts" in producer and manifest.get("files") != producer["artifacts"]:
            raise ValueError("Artifact snapshot differs from the completed attempt")
        selected = binding["path"]
        _relative(selected, wildcard=True)
        entries = [r for r in manifest["files"] if selected == "*" or r["path"] == selected]
        if not entries and selected != "*":
            raise ValueError(f"Requested artifact {selected} is absent")
        for entry in entries:
            content = _bytes(_inside(archive, entry["archive"], exists=True), remaining)
            remaining -= len(content)
            if sha256(content).hexdigest() != entry["sha256"]:
                raise ValueError("Sealed artifact changed after publication")
            proof = entry.get("execution")
            if binding.get("execution") and not proof:
                raise ValueError("Requested artifact has no verified computation receipt")
            if proof:
                receipt_path = _inside(run_dir, proof["path"], exists=True, trusted=True)
                raw = _bytes(receipt_path, get_env_config().swarm.swarm_handoff_max_file_bytes)
                if sha256(raw).hexdigest() != proof["sha256"]:
                    raise ValueError("Source execution receipt changed")
                if proof.get("kind") == "tool_result":
                    original = _script_outputs(run_dir / "nodes" / attempt,
                                               get_env_config().swarm.swarm_handoff_max_file_bytes)
                    if original.get(proof["output_path"]) != proof:
                        raise ValueError("Artifact is not bound to the successful script execution")
                else:
                    receipt = json.loads(raw)
                    if (receipt.get("status") != "ok"
                            or receipt.get("outputs", {}).get(proof["output_path"]) != entry["sha256"]
                            or proof["output_sha256"] != entry["sha256"]):
                        raise ValueError("Artifact is not bound to the successful execution")
            destination = binding.get("copy_to") or str(PurePosixPath("upstream") / binding["source"] / entry["path"])
            if selected == "*" and binding.get("copy_to"):
                destination = str(PurePosixPath(destination) / entry["path"])
            target = _inside(work, destination)
            prior = old_by_path.get(str(target.relative_to(work)))
            if target.exists() and target.read_bytes() != content:
                if (not prior or prior["source"] != binding["source"] or prior["attempt_id"] == attempt
                        or sha256(_bytes(target, get_env_config().swarm.swarm_handoff_max_file_bytes)).hexdigest()
                        != prior["sha256"]):
                    raise ValueError("Handoff would overwrite an existing changed artifact")
                # Only replace the exact host-created copy from an older producer attempt.
                target.write_bytes(content)
            else:
                _write(target, content)
            delivered.append({"source": binding["source"], "attempt_id": attempt, "path": str(target.relative_to(work)),
                              "original_path": entry["path"], "sha256": entry["sha256"], "size": len(content),
                              "execution": proof})
    if delivered:
        updated = {**old_by_path, **{entry["path"]: entry for entry in delivered}}
        delivery_index.parent.mkdir(parents=True, exist_ok=True)
        delivery_index.write_text(json.dumps(list(updated.values()), sort_keys=True))
    return delivered


def verify_exports(run_dir: Path, attempt: str, artifacts: list[dict]) -> None:
    """Validate completed attempt artifacts before reusing its checkpoint.

    Args:
        run_dir: Source or copied research run.
        attempt: Completed role attempt ID.
        artifacts: Original exported metadata stored in the host event journal.

    Raises:
        ValueError: Snapshot metadata, bytes or computation receipts changed.
        OSError: Recorded artifacts cannot be read.
    """
    work = _inside(run_dir / "nodes", attempt)
    archive = _archive(work)
    manifest_path = _inside(archive, attempt + ".json")
    if not artifacts and not manifest_path.exists():
        return
    maximum = get_env_config().swarm.swarm_handoff_max_file_bytes
    manifest = json.loads(_bytes(manifest_path, maximum))
    if manifest.get("attempt_id") != attempt or manifest.get("files") != artifacts:
        raise ValueError("Checkpoint artifact metadata changed")
    for entry in artifacts:
        raw = _bytes(_inside(archive, entry["archive"], exists=True), maximum)
        if sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Checkpoint artifact snapshot changed")
        proof = entry.get("execution")
        if not proof:
            continue
        original = _bytes(_inside(run_dir, proof["path"], exists=True, trusted=True), maximum)
        if sha256(original).hexdigest() != proof["sha256"]:
            raise ValueError("Checkpoint computation provenance changed")
        if proof.get("kind") == "tool_result":
            if _script_outputs(work, maximum).get(proof["output_path"]) != proof:
                raise ValueError("Checkpoint script provenance changed")
        elif (json.loads(original).get("outputs", {}).get(proof["output_path"]) != entry["sha256"]
              or proof.get("output_sha256") != entry["sha256"]):
            raise ValueError("Checkpoint computation output changed")


def deliver_lead_handoffs(worker) -> list[dict]:
    """Deliver current report inputs after dispatch or checkpoint recovery.

    Args:
        worker: Lead execution instance with current attempts and its compiled playbook.

    Returns:
        Copied report inputs, or no files while an upstream step remains unfinished.

    Raises:
        ValueError: A completed producer's required file cannot be delivered safely.
    """
    from .lead_attempts import _current_attempts

    playbook = getattr(worker, "playbook", None)
    bindings = getattr(playbook, "lead_handoffs", ())
    evidence_bindings = getattr(playbook, "lead_evidence_handoffs", ())
    worker.lead_handoff_files = []
    worker.lead_handoff_evidence = {}
    worker.lead_handoff_error = None
    if not bindings and not evidence_bindings:
        return []
    with worker.lock:
        producers = _current_attempts(worker.attempts)
    if any(producers.get(item["source"], {}).get("status") != "complete"
           for item in (*bindings, *evidence_bindings)):
        worker.lead_handoff_error = "Report artifact producer has not completed"
        return []
    if evidence_bindings:
        worker.lead_handoff_evidence = select_handoff_evidence(evidence_bindings, producers, worker.capture.records())
    try:
        files = deliver_handoffs(worker.directory, worker.directory / "nodes/lead", bindings, producers)
    except (OSError, ValueError) as exc:
        worker.lead_handoff_error = str(exc)
        raise ValueError(f"Report artifact handoff failed: {exc}") from exc
    # Lead read_file resolves paths from the run directory, unlike child roles.
    files = [{**entry, "path": f"nodes/lead/{entry['path']}"} for entry in files]
    worker.lead_handoff_files = files
    return files


def select_handoff_evidence(specs: tuple[dict, ...], previous: Mapping, records: Mapping, *, blind: bool = False) -> dict:
    """Select original evidence kinds from explicitly named predecessor attempts.

    Args:
        specs: Upstream step and selected observation, calculation or analysis kinds.
        previous: Current predecessor attempts with their host-recorded evidence IDs.
        records: Evidence visible to the coordinating lead.
        blind: Whether this is a sealed independent opening.

    Returns:
        Original evidence records, preserving their kinds and execution receipts.

    Raises:
        ValueError: Peer evidence would enter a blind opening or a source is unavailable.
    """
    if blind and specs:
        raise ValueError("Blind openings cannot receive predecessor evidence handoffs")
    selected = {}
    for binding in specs:
        source = previous.get(binding["source"])
        if not source or source.get("status") not in {"complete", "partial"} or source.get("needs_review"):
            raise ValueError("The evidence producer is unavailable or superseded")
        kinds = set(binding["kinds"])
        if not kinds or kinds - {"observation", "calculation", "analysis"}:
            raise ValueError("Unknown evidence handoff kind")
        direct = {*(source.get("evidence_ids") or ()), source.get("answer_id")}
        inherited = set(source.get("inherited_evidence_ids") or ())
        for key in direct | inherited:
            record = records.get(key)
            if record is None or str(record.kind) == "failure":
                continue
            kind = str(record.kind)
            if kind == "computation" or record.source in {"bash", "quantlib_call"}:
                kind = "calculation"
            # A producer can forward inherited source observations. Calculations
            # and opinions must come from the explicitly selected producer.
            if key not in direct and kind != "observation":
                continue
            if kind in kinds:
                selected[key] = record
    return selected
