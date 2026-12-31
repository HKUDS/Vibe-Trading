"""Scheduled research jobs that target a research project (#2518).

The job's session is created attached to the project and pinned
(``api/scheduled_routes.py``). When a run finishes, its briefing becomes a new
revision of one note per job in that project; the note id is kept on the job.
"""

from __future__ import annotations

import json
from hashlib import sha256
import logging
import re
from datetime import datetime, timezone
from typing import Any

from src.projects.models import NoteRevision

logger = logging.getLogger(__name__)


def _idea_pin(store, project_id, idea_id):
    """Keep a definition fingerprint without copying the thesis or strategy code."""
    from src.projects.store import idea_definition_sha256

    pin = {"idea_id": idea_id}
    try:
        idea = store.get_idea(idea_id)
        if (idea is None or idea.project_id != project_id or idea.idea_id != idea_id
                or not isinstance(idea.title, str) or not isinstance(idea.stage, str)):
            return pin
        digest = idea_definition_sha256(idea)
    except (KeyError, OSError, TypeError, ValueError):
        return pin
    return dict(pin, idea_title=idea.title, idea_stage=idea.stage, idea_definition_sha256=digest)


def _idea_check(original, row):
    """Compare the filed definition separately from the underlying result."""
    check = {}
    if original.get("idea_id"):
        if not original.get("idea_definition_sha256"):
            check["idea_status"] = "no_baseline"
        elif not row or row.get("idea_id") != original["idea_id"] or not row.get("idea_definition_sha256"):
            check["idea_status"] = "unavailable"
        else:
            check["idea_status"] = ("matches" if original["idea_definition_sha256"] == row["idea_definition_sha256"]
                                    else "changed")
            if original.get("idea_stage") != row.get("idea_stage"):
                check["current_stage"] = row["idea_stage"]
    return check


def _investigation_status(store, note):
    """Reduce an owner filing to a status without copying account or inbox data."""
    from src.projects.lifecycle import investigation_check

    check = investigation_check(store, note)
    if not check:
        return "unavailable"
    results = [check[key] for key in ("receipt", "note_text", "details", "prior_receipts", "snapshots", "market_files")
               if key in check]
    results.extend(row["status"] for row in check["reports"])
    for status in ("invalid_revision", "changed", "unavailable", "no_baseline"):
        if status in results:
            return status
    return "matches" if results and all(s == "matches" for s in results) else "unavailable"


def _investigation_links(store, project_id, idea_pins):
    """Snapshot only the latest owner-filed investigations in the project."""
    for note in store.list_notes(project_id):
        if (note.project_id != project_id or note.review_links is not None or not note.filed_reference
                or not re.fullmatch(r"note_[0-9a-f]{12}_r[1-9][0-9]*@[a-f0-9]{64}", note.filed_reference)
                or note.revision_id != f"{note.note_id}_r{note.revision_number}"):
            continue
        status = _investigation_status(store, note)
        if note.idea_id and note.idea_id not in idea_pins:
            idea_pins[note.idea_id] = _idea_pin(store, project_id, note.idea_id)
        yield dict(kind="investigation", edge_id=note.note_id, project_revision=note.filed_reference,
                   filing_status=status, available_at_filing=status == "matches", **idea_pins.get(note.idea_id, {}))


def _recheck_investigation(store, project_id, original):
    """Verify the exact version previously filed, even after a new note revision."""
    note_id = original["edge_id"]
    try:
        note, revisions = store.filed_revision(original["project_revision"])
        if note.project_id != project_id or note.note_id != note_id or note.review_links is not None:
            return {"status": "unavailable"}
        status = _investigation_status(store, note)
        result = {"status": status if original.get("available_at_filing") else "no_baseline",
                  "current_status": status}
        if revisions is None:
            result["revision_history_incomplete"] = True
        elif revisions[-1].revision_number > note.revision_number:
            result["newer_revision"] = True
        return result
    except (KeyError, OSError, TypeError, ValueError):
        return {"status": "unavailable"}


def _review_links(store, project_id, note_id=None, *, filed=None, prior_filing=None):
    """Freeze local evidence checks at filing, without account identifiers or balances."""
    from src.projects.lifecycle import _PAPER_COMPARISON, _PAPER_PROGRESS, research_records

    edges = [edge for edge in store.edges(project_id, include_stale=False)
             if edge.kind in {"run", "paper"} and isinstance(edge.attrs, dict)]
    baselines = {}
    prior = filed
    if filed is not None:
        selected = {link["edge_id"] for link in filed.review_links}
        edges = [edge for edge in edges if edge.edge_id in selected]
    elif note_id:
        # Other jobs and manual revisions may share this note. A missing
        # receipt must never shift the comparison to a different observation.
        prior = next((rev for rev in reversed(store.revisions(note_id))
                      if rev.project_id == project_id and rev.review_links is not None
                      and (prior_filing is None or rev.filed_reference == prior_filing)), None)
    if prior and (filed is not None or store.verify_revision(prior)):
        baselines = {
            link["edge_id"]: {**link, "compared_revision": prior.revision_number}
            for link in prior.review_links if link.get("kind") == "paper" and link.get("available_at_filing")
        }
    if filed is not None:
        for baseline in baselines.values():
            baseline["verify_schema"] = baseline.get("history_schema")
    links = []
    idea_pins = {}
    for edge, record in zip(edges, research_records(edges, review_baselines=baselines), strict=True):
        attrs = edge.attrs
        digest = attrs.get("report_sha256")
        if digest is None and edge.kind == "paper" and record["available"]:
            # The lifecycle reader only inherits a unique, pre-existing pin
            # after the binding, strategy source and report artifacts agree.
            digest = record["report_sha256"]
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            continue
        link = {"edge_id": edge.edge_id, "kind": edge.kind, "report_sha256": digest}
        if edge.kind == "paper":
            version = attrs.get("version")
            if not isinstance(version, str) or not re.fullmatch("[a-f0-9]{64}", version):
                continue
            link["version"] = version
            run = attrs.get("run_id")
        elif isinstance(edge.dst, dict) and edge.dst.get("root") == "runs":
            run = edge.dst.get("path")
            if attrs.get("study_id"):
                link["kind"] = "study"
                hashes = attrs.get("input_hashes")
                if isinstance(hashes, dict):
                    for name in ("source_card_sha256", "request_sha256", "replay_sha256", "audit_sha256"):
                        value = hashes.get(name)
                        if isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value):
                            link[name] = value
        else:
            continue
        if isinstance(run, str) and run not in {".", ".."} and re.fullmatch(r"[\w.-]+", run):
            link["run_id"] = run
        if record.get("replay"):
            link["replay"] = True
        if record.get("factor_audit"):
            link["factor_audit"] = True
        if edge.src.startswith("idea_"):
            if edge.src not in idea_pins:
                idea_pins[edge.src] = _idea_pin(store, project_id, edge.src)
            link.update(idea_pins[edge.src])
            if record.get("launch_sha256"):
                link["launch_sha256"] = record["launch_sha256"]
        link["available_at_filing"] = record["available"]
        if record["available"]:
            for key in ("checked_files", "replay_files", "audit_files", *_PAPER_PROGRESS, *_PAPER_COMPARISON):
                if record.get(key) is not None:
                    link[key] = record[key]
        if filed is None and prior and link.get("compared_revision") == prior.revision_number:
            link["compared_identity"] = prior.identity_hash
        links.append(link)
    if filed is None:
        links.extend(_investigation_links(store, project_id, idea_pins))
    return links


def review_checks(store, revision):
    """Compare a filed note with its current local evidence without changing the note.

    Args:
        store: Project store used to load the note.
        revision: Latest scheduled revision carrying the filed links.

    Returns:
        Current check status by original edge ID. No account details or balances.
    """
    links = revision.review_links
    if revision.legacy_provenance or not store.verify_revision(revision):
        return {link["edge_id"]: {"status": "invalid_revision"} for link in links}
    current = {row["edge_id"]: row for row in _review_links(store, revision.project_id, filed=revision)}
    checks = {}
    for original in links:
        key = original["edge_id"]
        if original["kind"] == "investigation":
            check = _recheck_investigation(store, revision.project_id, original)
            if original.get("idea_id"):
                check.update(_idea_check(original, _idea_pin(store, revision.project_id, original["idea_id"])))
            checks[key] = check
            continue
        row = current.get(key)
        if not original.get("available_at_filing"):
            check = {"status": "no_baseline"}
        elif not row or not row["available_at_filing"]:
            check = {"status": "unavailable"}
        elif any(original.get(field) != row.get(field) for field in
                 ("kind", "run_id", "report_sha256", "version", "source_card_sha256")):
            check = {"status": "changed"}
        elif original.get("launch_sha256") and original["launch_sha256"] != row.get("launch_sha256"):
            check = {"status": "changed"}
        elif row["kind"] == "study" and not original.get("request_sha256"):
            check = {"status": "no_baseline"}
        elif row.get("replay") and not original.get("replay_sha256"):
            check = {"status": "no_baseline"}
        elif row.get("factor_audit") and not original.get("audit_sha256"):
            check = {"status": "no_baseline"}
        elif (original.get("request_sha256") != row.get("request_sha256")
              or original.get("audit_sha256") != row.get("audit_sha256")
              or original.get("replay_sha256") != row.get("replay_sha256")):
            check = {"status": "changed"}
        elif row["kind"] != "paper":
            check = {"status": "matches"}
        elif original.get("attachment_sha256") and original["attachment_sha256"] != row.get("attachment_sha256"):
            check = {"status": "changed"}
        elif row.get("confirmed_history_changed"):
            check = {"status": "changed"}
            if row.get("changed_sections"):
                check["changed_sections"] = row["changed_sections"].split(",")
        elif "new_confirmed_sessions" not in row:
            check = {"status": "no_baseline"}
        elif row["new_confirmed_sessions"]:
            check = {"status": "extended", "new_confirmed_sessions": row["new_confirmed_sessions"]}
        else:
            check = {"status": "matches"}
        if row and row["kind"] == "paper" and row.get("performance_gap"):
            check.update(performance_gap=row["performance_gap"], performance_gap_date=row["performance_gap_date"])
        if row and row["kind"] == "paper" and row.get("basket_version_gap"):
            check["basket_version_gap"] = row["basket_version_gap"]
        if original.get("launch_sha256") and row and row.get("idea_definition_sha256"):
            check["launch_matches"] = original["launch_sha256"] == row["idea_definition_sha256"]
        check.update(_idea_check(original, row))
        checks[key] = check
    return checks


def save_briefing(job: Any, session_id: str, text: str, now_ms: int) -> str | None:
    """Save a finished run's briefing into the job's project.

    Args:
        job: The scheduled job, with ``project_id`` set.
        session_id: Session the run used.
        text: The briefing the run produced.
        now_ms: Epoch milliseconds of the record.

    Returns:
        The job's note id, or None when nothing was saved (a failure never
        fails the job's bookkeeping; it is logged).
    """
    revision = file_briefing(job, session_id, text, now_ms)
    return revision.note_id if revision else None


def _snapshot_digest(job, links, text=None):
    data = [job.id, job.project_id, job.project_note_id, job.delivery.session_id,
            job.delivery.briefing_sha256, job.run_history[0]["briefing_observed_at"], links]
    if text is not None:
        data.append(sha256(text.strip().encode()).hexdigest())
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def capture_review(job, text):
    """Freeze evidence when the first completed briefing is observed.

    Args:
        job: Active project firing with its session and reply digest.
        text: Original completed reply before note normalization.

    Returns:
        A private snapshot, empty of links if evidence could not be read.
    """
    from src.projects.shared import get_store

    try:
        links = _review_links(get_store(), job.project_id, job.project_note_id,
                              prior_filing=job._last_project_revision)
    except Exception:
        # A delayed read could claim new research was available at completion.
        logger.warning("Could not capture review evidence for job %s", job.id, exc_info=True)
        links = []
    return {"links": links, "digest": _snapshot_digest(job, links, text), "version": 2}


def _matches_snapshot(job, links, text):
    snapshot = job._review_snapshot
    version = snapshot.get("version", 1)
    return (isinstance(links, list) and version in (1, 2)
            and snapshot["digest"] == _snapshot_digest(job, links, text if version == 2 else None))


def _review_day(observed_ms):
    return datetime.fromtimestamp(observed_ms / 1000, tz=timezone.utc).date().isoformat()


def recover_briefing(job):
    """Recover an interrupted local filing without using a newer session reply.

    Args:
        job: Pending firing with a persisted completion snapshot.

    Returns:
        The unique verified original revision, or None without sufficient proof.
    """
    from src.projects.shared import get_store

    snapshot = job._review_snapshot
    if not isinstance(snapshot, dict) or snapshot.get("version") != 2:
        return None
    try:
        store = get_store()
        notes = [job.project_note_id] if job.project_note_id else [
            note.note_id for note in store.list_notes(job.project_id)
        ]
        history = [r for note_id in notes for r in store.revisions(note_id)]
        previous = job._last_project_revision
        if previous is not None and not any(r.filed_reference == previous for r in history):
            return None
        matches = [r for r in history if r.session_id == job.delivery.session_id and r.review_links is not None]
        if len(matches) != 1:
            return None
        revision, _ = store.filed_revision(matches[0].filed_reference)
        if (revision.project_id == job.project_id and revision.session_id == job.delivery.session_id
                and revision.data_as_of == _review_day(job.run_history[0]["briefing_observed_at"])
                and _matches_snapshot(job, snapshot["links"], revision.content)
                and _matches_snapshot(job, revision.review_links, revision.content)):
            from .research_hooks import scheduled_review
            scheduled_review(store, job, revision.content, job.run_history[0]["briefing_observed_at"])
            return revision
    except Exception:
        logger.warning("Could not verify prior project filing for job %s", job.id)
    return None


def file_briefing(job: Any, session_id: str, text: str, observed_ms: int, *, frozen=False) -> NoteRevision | None:
    """File the original reply and return the exact revision, including on retry.

    Args:
        job: Project-bound job.
        session_id: Original firing's session.
        text: First completed reply.
        observed_ms: UTC epoch milliseconds when completion was observed.
        frozen: Use only evidence captured with the scheduled completion.

    Returns:
        The verified filing or None if it cannot be established.
    """
    from src.projects.shared import get_store

    if not text or not text.strip():
        return None
    try:
        store = get_store()
        note_id = job.project_note_id
        if frozen:
            snapshot = job._review_snapshot
            # Pending firings from before snapshot capture have no provable baseline.
            links = snapshot["links"] if snapshot is not None else []
            if snapshot is not None and (
                not _matches_snapshot(job, links, text)
                or observed_ms != job.run_history[0]["briefing_observed_at"]
                or session_id != job.delivery.session_id
                or sha256(text.encode()).hexdigest() != job.delivery.briefing_sha256
            ):
                raise ValueError("Scheduled review evidence changed before filing.")
        else:
            links = _review_links(store, job.project_id, note_id, prior_filing=getattr(job, "_last_project_revision", None))
        as_of = _review_day(observed_ms)
        revision, _ = store.save_note(
            content=text,
            data_as_of=as_of,
            project_id=job.project_id,
            prior_filing=getattr(job, "_last_project_revision", None),
            note_id=note_id,
            subject=None if note_id else f"Scheduled: {job.title or job.id}",
            session_id=session_id,
            # Scheduled text is a new observation, never an endorsement of
            # references or verification attached to an earlier revision.
            evidence=[],
            review_links=links,
            verification_status="unverified",
        )
        # Deduplication can recover a previous write after a crash. Never
        # acknowledge a different reply or damaged evidence as this firing.
        if (revision.project_id != job.project_id or revision.session_id != session_id
                or revision.content != text.strip() or not revision.filed_reference
                or revision.revision_id != f"{revision.note_id}_r{revision.revision_number}"
                or (frozen and snapshot is not None and (
                    revision.data_as_of != as_of or not _matches_snapshot(job, revision.review_links, text)
                ))
                or not store.verify_revision(revision)):
            raise ValueError("The saved review does not match the original briefing.")
        from .research_hooks import scheduled_review
        scheduled_review(store, job, text, observed_ms)
        return revision
    except Exception:  # noqa: BLE001 - the job's verdict must be recorded regardless
        logger.warning("Could not save scheduled job %s briefing into project %s", job.id, job.project_id,
                       exc_info=True)
        return None
