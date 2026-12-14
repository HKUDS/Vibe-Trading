"""Fork live Desk runs at committed step boundaries, retaining pinned evidence IDs."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict
from graphlib import TopologicalSorter
from pathlib import Path

from pydantic import TypeAdapter

from src.run_store.models import RunStatus
from src.tools.redaction import redact_text

from .handoffs import verify_exports
from .lead_attempts import latest_attempts
from .lead_budget import RunBudget
from .ledger import _atomic_write_json, _digest
from .playbook import Playbook

_PLAN = "checkpoint.json"


def _plain(value):
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    return redact_text(value) if isinstance(value, str) else value


def save_plan(directory, playbook, budget, identity):
    """Write the resolved plan without provider configuration or credentials.

    Args:
        directory: New run directory.
        playbook: Compiled playbook with bound roles.
        budget: Effective limits.
        identity: Frozen symbol ledger.
    """
    payload = _plain({"version": 1, "playbook": asdict(playbook), "budget": asdict(budget), "identity": identity})
    _atomic_write_json(directory / _PLAN, {"payload": payload, "digest": _digest(payload)})


def _local(root: Path, relative: str) -> Path:
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("Checkpoint paths must not be symbolic links")
    return path


def _read(root, relative):
    return json.loads(_local(root, relative).read_text(encoding="utf-8"))


def retry_run(store, run_id: str, *, resume: bool = False) -> str:
    """Launch a new Desk run from an immutable previous plan.

    Args:
        store: Shared research archive.
        run_id: Previous run ID.
        resume: Retain completed attempts of an incomplete run.

    Returns:
        New run ID.

    Raises:
        LookupError: If the source is absent.
        ValueError: If the source is active or incompatible.
        OSError: If the archive is unavailable.
    """
    from . import entry, lead

    directory = store.run_dir(run_id)
    if directory.is_symlink():
        raise ValueError("Invalid checkpoint directory")
    run = store.load_run(run_id)
    if run is None:
        raise LookupError("Run not found")
    if run.kind == "desk" and run.status in (RunStatus.pending, RunStatus.running):
        run = store.recover_desk_run(run_id) or run
    run = store.reconcile_run(run, write=False)
    if run.status in (RunStatus.pending, RunStatus.running):
        raise ValueError("Cannot retry an active run. Cancel or reap it first.")
    if resume and run.status == RunStatus.completed and not run.report_is_partial:
        raise ValueError("Cannot resume a completed run")
    if run.kind != "desk":
        if run.tasks and run.agents:
            from .archive import archived_playbook

            return lead.start_desk_run(
                archived_playbook(run), as_of=None, budget=RunBudget(), origin_session=run.session_id,
                retry_source=run.id, resume=resume, archive=store,
            )
        if not resume:
            return entry.start_desk_run(run.preset_name, run.user_vars, session_id=run.session_id)
    if not _local(directory, _PLAN).is_file():
        raise ValueError("No compatible live Desk checkpoint. Start a new research run from the original inputs.")
    try:
        document = _read(directory, _PLAN)
        plan = document["payload"]
        if plan["version"] != 1 or _digest(plan) != document["digest"]:
            raise ValueError("Plan checksum mismatch")
        playbook = TypeAdapter(Playbook).validate_python(plan["playbook"])
        budget = TypeAdapter(RunBudget).validate_python(plan["budget"])
        if playbook.definition_id != run.preset_name or run.id != run_id:
            raise ValueError("Plan mismatch")
        identity = plan["identity"]
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError("Invalid Desk checkpoint") from exc
    for step in playbook.steps:
        card = lead.load_role_card(step.role_id)
        mode = lead._find_mode(card, step.mode, step.step_id)
        if step.role_binding != lead._role_binding(card, mode):
            raise ValueError(f"Role binding changed for {step.step_id}. Start a new run.")
    return lead.start_desk_run(
        playbook, as_of=None, budget=budget, origin_session=run.session_id, identity_snapshot=identity,
        retry_source=run_id, resume=resume, archive=store,
    )


def save_attempt(worker, row):
    """Seal a completed answer and its presentation metadata before journaling success.

    Args:
        worker: Active lead run.
        row: Redacted step completion event.
    """
    capture = worker.capture
    owner = row["attempt_id"]
    with capture.lock:
        payload = {
            "row": _digest({k: v for k, v in row.items() if k not in ("run_id", "reused_from")}),
            "snapshot": capture.head,
            "intervals": dict(capture._market_intervals),
            "presented": {k: list(v) for k, v in capture.presentations.get(owner, {}).items()},
        }
    _atomic_write_json(worker.directory / "checkpoints" / f"{owner}.json", payload)


def _copy(source: Path, target: Path):
    if source.is_symlink():
        raise ValueError("Unsafe file in Desk checkpoint")
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            _copy(child, target / child.name)
    elif source.is_file() and source.stat().st_nlink == 1:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    else:
        raise ValueError("Checkpoint contains a non-regular file or hard link")


def restore_attempts(worker, source_id: str):
    """Restore a consistent dependency prefix and its verified artifacts.

    Args:
        worker: New lead run before any model submission.
        source_id: Terminal source run ID.

    Raises:
        ValueError: If evidence, attempts or exported files fail validation.
        OSError: If checkpoint files cannot be read or copied.
    """
    source = worker.store.run_dir(source_id)
    original = worker.store.load_run(source_id)
    if original is None:
        raise ValueError("Missing source run")
    if original.kind != "desk":
        from .archive import restore_classic

        restore_classic(worker, worker.store.hydrate_run(original))
        return
    latest = latest_attempts(worker.store.read_events(source_id))
    graph = {key: step.after for key, step in worker.steps.items()}
    kept = {}
    for key in TopologicalSorter(graph).static_order():
        row = latest.get(key, {})
        if row.get("status") != "complete" or not row.get("answer_id"):
            continue
        if any(parent not in kept or (
            not row.get("blind") and row.get("input_attempts", {}).get(parent) != kept[parent]["attempt_id"]
        ) for parent in graph[key]):
            continue
        kept[key] = {k: v for k, v in row.items() if k != "run_id"}
    if not kept:
        return
    capture = worker.capture
    desk = worker.directory / "desk"
    # Preserve snapshot hashes and producer grants for computation receipts. The
    # new run projects only selected IDs, never abandoned or superseded answers.
    _copy(_local(source, "desk/ledger.json"), desk / "ledger.json")
    snapshot = capture.ledger.get_snapshot()
    capture.head = snapshot.snapshot_id
    capture.count = max((int(key[1:]) for key in snapshot.evidence_ids), default=0)
    origins = _read(source, "desk/lead-evidence-origins.json")
    selected = set()
    for key, row in kept.items():
        owner = row["attempt_id"]
        if not re.fullmatch("[a-f0-9]{32}", owner):
            raise ValueError("Invalid Desk attempt ID")
        seal = _read(source, f"checkpoints/{owner}.json")
        if seal["row"] != _digest({k: v for k, v in row.items() if k != "reused_from"}):
            raise ValueError("Desk checkpoint attempt changed")
        ids = [*row["evidence_ids"], row["answer_id"]]
        if not set(ids) <= capture.ledger.get_snapshot(seal["snapshot"]).evidence_ids or any(
            origins[eid]["owner"] != owner for eid in ids
        ):
            raise ValueError("Checkpoint evidence does not match its owner")
        selected.update(ids)
        selected.update(row.get("inherited_evidence_ids", ()))
        capture.origins[owner] = row["blind_group"], row["generation"]
        capture.grants[owner] = True
        capture.by_owner[owner] = ids
        capture._market_intervals.update(seal["intervals"])
        capture.presentations[owner] = {
            eid: frozenset(map(tuple, fields)) for eid, fields in seal["presented"].items()
        }
        for part in (owner, f".handoffs/{owner}.json", f".handoffs/{owner}"):
            path = _local(source, f"nodes/{part}")
            if part == owner or path.exists():
                _copy(path, worker.directory / "nodes" / part)
        verify_exports(worker.directory, owner, row.get("artifacts", []))
    records = capture.records()
    # Include observed inputs consumed by retained computations, even if the
    # lead collected them before the first delegation.
    pending = list(selected)
    while pending:
        eid = pending.pop()
        if eid not in records:
            raise ValueError("Checkpoint evidence or computation receipt could not be verified")
        parents = set(records[eid].parent_evidence_ids) - selected
        pending.extend(parents)
        selected.update(parents)
    hidden = snapshot.evidence_ids - selected
    _atomic_write_json(desk / "excluded.json", sorted(hidden))
    capture.ledger.excluded = hidden
    capture.provenance = {eid: origins[eid] for eid in selected}
    _atomic_write_json(desk / "lead-evidence-origins.json", capture.provenance)
    for key, row in kept.items():
        worker.generations[key] = row["generation"]
        worker.reused.add(key)
        row["reused_from"] = source_id
        worker.attempts[key] = row
        worker.emit("desk.step.started", {**row, "status": "running"}, task_id=key)
        worker.emit("desk.step.finished", row, task_id=key)
