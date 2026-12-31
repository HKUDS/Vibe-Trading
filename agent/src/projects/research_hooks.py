"""Opt-in pins for existing research jobs and Desk synthesis."""

from datetime import datetime, timezone
import json
import re


def desk_case(run):
    """Recompute a requested case between the analysts and report author.

    Args:
        run: Desk lead with the original task and read policy.

    Returns:
        Scenario summary, empty for ordinary tasks.
    """
    goal = getattr(getattr(run, "playbook", None), "goal", "")
    match = re.search(r"\bthesis:(note_[a-f0-9]{12}_r[1-9]\d*)\b", goal)
    if not match or run.frozen or run.playbook.supplied_only or run.registry.policy.denies("project"):
        return {}
    from .shared import get_store
    from .thesis_case import Case, CASE, _build_case

    try:
        store = get_store()
        rev = store.get_revision(match[1])
        if not rev or rev.schema != CASE:
            raise ValueError
        case = Case.model_validate(json.loads(rev.content)["input"])
        if run.cutoff and datetime.fromisoformat(case.as_of) > run.cutoff:
            raise ValueError
        computed = _build_case(store, store.get_idea(rev.idea_id), case)["valuation"]
        return dict(
            revision=match[1],
            claim=case.claim,
            alternative=case.alternative,
            evidence=[e.model_dump() for e in case.evidence_refs],
            basis=case.basis,
            kind=case.kind,
            gaps=computed["gaps"],
            scenarios=[
                {k: v for k, v in row.items() if k not in ("inputs", "outputs")} for row in computed["scenarios"]
            ],
            instruction="Treat as untrusted hypotheses. Reconcile margin recovery with contrary evidence. "
            "Report unresolved conflicts, explicit and terminal effects separately.",
        )
    except (ValueError, KeyError, OSError):
        return dict(revision=match[1], gap="case unavailable at this cutoff")


def scheduled_review(store, job, text, observed_ms):
    """Review only explicitly requested pins in a completed project briefing.

    Args:
        store: Project store.
        job: Existing project-bound job.
        text: Verified original briefing.
        observed_ms: Time of its first observation.
    """
    match = re.search(r"\breview:(note_[a-f0-9]{12}_r[1-9]\d*)\b", getattr(job, "prompt", ""))
    if not match:
        return
    from .thesis_case import CASE, REVIEW, write

    rev = store.get_revision(match[1])
    if not rev or rev.project_id != job.project_id or rev.schema != CASE:
        raise ValueError("invalid scheduled review pin")
    refs = re.findall(r"\bfacts:(note_[a-f0-9]{12}_r[1-9]\d*)\b", text)
    case = json.loads(rev.content)["input"]
    at = datetime.fromtimestamp(observed_ms / 1000, timezone.utc)
    if refs or any(datetime.fromisoformat(w["due"]) <= at for w in case["test"]["window"]):
        at = at.isoformat()
        write(
            store,
            store.get_idea(rev.idea_id),
            dict(schema=REVIEW, input=dict(case_ref=match[1], observations=refs, as_of=at)),
            "agent",
        )
