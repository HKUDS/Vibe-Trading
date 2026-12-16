"""Durable confirmation proposals for scheduled-research mutations."""

from __future__ import annotations

from hashlib import sha256
import json
import os
import re
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, Mapping

from src.config.paths import get_runtime_root
from src.scheduled_research.store import DuplicateJobError, _job_revision
from src.scheduled_research.service import (
    build_job_from_draft,
    check_review_project,
    default_store,
    public_job,
    scheduler_status,
)
from src.scheduling.system_jobs import is_system_job_id

_ID_RE = re.compile(r"^srp_[0-9a-f]{32}$")
_TTL_MS = 15 * 60 * 1000
_LOCK = threading.Lock()


class ProposalError(ValueError):
    pass


def _path(proposal_id: str) -> Path:
    if not _ID_RE.fullmatch(proposal_id):
        raise ProposalError("invalid scheduled research proposal id")
    return (
        get_runtime_root() / "scheduled_research" / "proposals" / f"{proposal_id}.json"
    )


def _write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        try:
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                handle.write(
                    (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode()
                )
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if fd >= 0:
                os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise
    os.chmod(path, 0o600)


def _read(proposal_id: str) -> dict[str, Any]:
    path = _path(proposal_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProposalError(f"proposal {proposal_id!r} is unknown") from exc
    if not isinstance(payload, dict):
        raise ProposalError("proposal record is malformed")
    return payload


def public_proposal(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "scheduled_research.proposal",
        "proposal_id": payload["proposal_id"],
        "operation": payload["operation"],
        "status": payload["status"],
        "expires_at": payload["expires_at"],
        "job": payload.get("job"),
        "job_id": payload.get("job_id"),
        "committed_job_id": payload.get("committed_job_id"),
    }


def _ensure_not_system_job(job_id: object, source_type: object, operation: str) -> None:
    """Refuse any proposal that would create, replace or cancel a system job.

    ``system:``-prefixed ids are seeded and repaired only by
    :func:`src.scheduling.system_jobs.ensure_system_jobs`; no user-facing
    surface may author, replace or remove them.
    """
    if is_system_job_id(job_id) or source_type == "system":
        raise ProposalError(
            f"scheduled research job {str(job_id)!r} is a protected system job "
            f"and cannot be {operation} by a proposal"
        )


def _target_digest(job):
    """Pin authored settings, including private routing, independently of run progress."""
    state = job.to_dict()
    for key in ("next_run_at", "last_run_at", "last_error", "failure_kind", "consecutive_failures",
                "execution_result", "run_history", "delivery", "last_verdict", "project_note_id", "status"):
        state.pop(key, None)
    return sha256(json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _check_target(payload, job):
    if not job or payload.get("target_digest") != _target_digest(job):
        raise ProposalError("Scheduled task changed. Review the current task and request a new proposal.")


def propose_create(
    draft: Mapping[str, Any], *, session_id: str | None = None
) -> dict[str, Any]:
    job = build_job_from_draft(draft, session_id=session_id)
    _ensure_not_system_job(job.id, job.source_type, "created")
    now = int(time.time() * 1000)
    payload = {
        "proposal_id": f"srp_{uuid.uuid4().hex}",
        "operation": "create",
        "status": "pending",
        "session_id": session_id,
        "created_at": now,
        "expires_at": now + _TTL_MS,
        "job": public_job(job),
        "target_digest": _target_digest(job),
        "internal_job": job.to_dict(),
    }
    _write(_path(payload["proposal_id"]), payload)
    return public_proposal(payload)


def propose_cancel(job_id: str, *, session_id: str | None = None) -> dict[str, Any]:
    job = default_store().get(job_id)
    if job is None:
        raise ProposalError(f"scheduled research job {job_id!r} was not found")
    _ensure_not_system_job(job.id, job.source_type, "cancelled")
    now = int(time.time() * 1000)
    payload = {
        "proposal_id": f"srp_{uuid.uuid4().hex}",
        "operation": "cancel",
        "status": "pending",
        "session_id": session_id,
        "created_at": now,
        "expires_at": now + _TTL_MS,
        "job_id": job_id,
        "job_revision": _job_revision(job),
        "job": public_job(job),
        "target_digest": _target_digest(job),
    }
    _write(_path(payload["proposal_id"]), payload)
    return public_proposal(payload)


def propose_control(job_id: str, operation: str, *, session_id: str | None = None) -> dict[str, Any]:
    """Prepare a user-confirmable tracking or research change.

    Args:
        job_id: Exact task key.
        operation: Requested control.
        session_id: Originating conversation.

    Returns:
        Public proposal with an immutable action and target.

    Raises:
        ProposalError: Unknown target or operation.
    """
    from src.scheduling.automation import _task_revision, snapshot

    if operation not in ("pause", "resume", "check"):
        raise ProposalError("unsupported operation")
    target = None
    if job_id.startswith(("paper:", "thesis:")):
        items = snapshot(job_id)["tasks"]
        if not items:
            raise ProposalError("unknown automation")
        revision = _task_revision(items[0])
        job = {"id": job_id, "title": items[0]["label"] + " · " + job_id}
    else:
        target = default_store().get(job_id)
        if not target or operation == "check":
            raise ProposalError("unknown or unsupported research operation")
        _ensure_not_system_job(job_id, target.source_type, operation)
        revision = _job_revision(target)
        job = public_job(target)
    now = int(time.time() * 1000)
    payload = dict(proposal_id=f"srp_{uuid.uuid4().hex}", operation=operation, status="pending",
                   session_id=session_id, created_at=now, expires_at=now + _TTL_MS, job_id=job_id, job=job,
                   job_revision=revision)
    if target is not None:
        payload["target_digest"] = _target_digest(target)
    _write(_path(payload["proposal_id"]), payload)
    return public_proposal(payload)


def load_proposal(proposal_id: str) -> dict[str, Any]:
    return public_proposal(_read(proposal_id))


def latest_pending_for_session(session_id: str) -> dict[str, Any] | None:
    """Return the newest pending proposal bound to one conversation."""
    directory = get_runtime_root() / "scheduled_research" / "proposals"
    if not directory.exists():
        return None
    newest: dict[str, Any] | None = None
    for path in directory.glob("srp_*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if (
            payload.get("session_id") != session_id
            or payload.get("status") != "pending"
        ):
            continue
        if newest is None or int(payload.get("created_at") or 0) > int(
            newest.get("created_at") or 0
        ):
            newest = payload
    return public_proposal(newest) if newest is not None else None


def commit_proposal(proposal_id: str) -> dict[str, Any]:
    with _LOCK:
        payload = _read(proposal_id)
        if payload.get("status") == "committed":
            return public_proposal(payload)
        if payload.get("status") != "pending":
            raise ProposalError(f"proposal is {payload.get('status')}")
        if int(payload.get("expires_at") or 0) < int(time.time() * 1000):
            payload["status"] = "expired"
            _write(_path(proposal_id), payload)
            raise ProposalError("proposal has expired")
        runtime = scheduler_status()
        if not runtime["executable"] and payload["operation"] in ("create","cancel"):
            raise ProposalError(
                "scheduled research executor is not enabled and running"
            )

        store = default_store()
        if payload["operation"] == "create":
            from src.scheduled_research.models import ScheduledResearchJob

            job = ScheduledResearchJob.from_dict(payload["internal_job"])
            # Authoritative re-check against the live store: proposal files
            # live under <runtime root>/scheduled_research/proposals/ and can
            # be hand-written or edited between propose and commit, and the
            # row on disk may have become a system job in between.
            _ensure_not_system_job(job.id, job.source_type, "created")
            existing = store.get(job.id)
            if existing is not None:
                _ensure_not_system_job(
                    existing.id, existing.source_type, "created"
                )
            if job.protect_pdf:
                from src.scheduled_research.service import email_pdf_password_configured

                if not email_pdf_password_configured():
                    raise ProposalError("PDF protection requested but no PDF password is configured")
            _check_target(payload, job)
            try:
                check_review_project(job.project_id)
            except ValueError as exc:
                raise ProposalError(str(exc)) from exc
            try:
                store.create(job)
            except DuplicateJobError as exc:
                raise ProposalError(str(exc)) from exc
            payload["committed_job_id"] = job.id
        elif payload["operation"] in ("pause", "resume", "check"):
            from src.scheduling.automation import change_research, control
            key = payload["job_id"]
            try:
                revision = payload.get("job_revision")
                if not revision:
                    raise ProposalError("Missing task version. Request a new proposal.")
                if key.startswith(("paper:", "thesis:")):
                    control(key, payload["operation"], expected_revision=revision)
                else:
                    _check_target(payload, store.get(key))
                    change_research(store, key, payload["operation"], expected_revision=revision)
            except ValueError as exc:
                raise ProposalError(str(exc)) from exc
            payload["committed_job_id"] = key
        elif payload["operation"] == "cancel":
            target = store.get(payload["job_id"])
            if target is not None:
                _ensure_not_system_job(target.id, target.source_type, "cancelled")
            _ensure_not_system_job(payload["job_id"], None, "cancelled")
            if target is None:
                raise ProposalError("scheduled research job no longer exists")
            _check_target(payload, target)
            if payload.get("job_revision") != _job_revision(target) or not store.delete(
                target.id, expected=target
            ):
                raise ProposalError("Task changed. Request a new proposal.")
            payload["committed_job_id"] = payload["job_id"]
        else:
            raise ProposalError("unsupported proposal operation")
        payload["status"] = "committed"
        payload["committed_at"] = int(time.time() * 1000)
        _write(_path(proposal_id), payload)
        return public_proposal(payload)


def discard_proposal(proposal_id: str) -> dict[str, Any]:
    with _LOCK:
        payload = _read(proposal_id)
        if payload.get("status") == "pending":
            payload["status"] = "discarded"
            _write(_path(proposal_id), payload)
        return public_proposal(payload)
