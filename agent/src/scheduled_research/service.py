"""Domain service shared by HTTP, tools, CLI and IM surfaces."""

from __future__ import annotations

import sys
import time
import uuid
from datetime import datetime
from typing import Any, Mapping

from src.channels.targets import resolve_delivery_target
from src.scheduled_research.executor import next_due, scheduler_enabled_from_env
from src.scheduled_research.models import (
    JobStatus,
    ScheduledResearchJob,
    is_interval_schedule,
    validate_schedule,
    validate_timezone,
    validate_timezone_shape,
)
from src.scheduled_research.playbooks import get_playbook
from src.scheduled_research.store import default_store as default_store
from src.scheduling.system_jobs import JOB_ID_RULE_MESSAGE, is_safe_job_id, is_system_job_id


def public_job(job: ScheduledResearchJob) -> dict[str, Any]:
    """Return the user-facing job shape without raw channel destination ids."""
    from src.notifications.briefings import projection

    receipt = projection(job)
    state = job.status.value
    if job.status in {JobStatus.PENDING, JobStatus.COMPLETED}:
        state = "active"
    return {
        "id": job.id,
        "title": job.title or job.id,
        "state": "paused" if job.paused else state,
        "project_id": job.project_id,
        "project_note_id": job.project_note_id,
        "execution_result": job.execution_result,
        "run_history": job.run_history[:5],
        "source": {
            "kind": job.source_type,
            "playbook_slug": job.playbook_slug,
            "prompt": job.prompt if job.source_type == "prompt" else None,
        },
        "schedule": {
            "expression": job.schedule,
            "timezone": job.timezone,
            "next_run_at": None if job.paused or job.status in (JobStatus.EXPIRED, JobStatus.FAILED, JobStatus.CANCELLED) else job.next_run_at,
            "end_at": job.end_at,
        },
        "delivery": {
            "channel": job.delivery_channel,
            "target_ref": job.delivery_target_ref,
            "target_label": job.delivery_target_label,
            "format": job.delivery_format,
            "protect_pdf": job.protect_pdf,
            "status": receipt["status"],
            "attempts": receipt["attempts"],
            "provider_message_id": receipt["provider_message_id"],
            "error": receipt["error"],
        },
        "last_run_at": job.last_run_at,
        "last_error": job.last_error,
    }


def scheduler_status() -> dict[str, Any]:
    """Return configuration and runtime state without starting the scheduler."""
    enabled = scheduler_enabled_from_env()
    running = False
    host = sys.modules.get("api_server") or sys.modules.get("agent.api_server")
    executor = getattr(host, "_scheduled_research_executor", None) if host else None
    if executor is None:
        try:
            from src.api import scheduled_routes

            executor = scheduled_routes._scheduled_research_executor
        except Exception:
            executor = None
    if executor is not None:
        running = bool(executor.is_running)
    return {"enabled": enabled, "running": running, "executable": enabled and running}


def email_pdf_password_configured() -> bool:
    """Return whether the active Email channel has a private PDF password.

    Returns:
        Password presence from the current SMTP settings used for delivery.
    """
    try:
        from src.channels.config import load_channels_config

        section = load_channels_config().get("email", {})
        return bool(section.get("pdf_password")) if isinstance(section, dict) else False
    except Exception:
        return False


def _parse_end_at(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError("end_at must be RFC3339 text or epoch milliseconds")
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        raise ValueError("end_at must be RFC3339 text or epoch milliseconds")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("end_at must be a valid RFC3339 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("end_at must include an explicit timezone offset")
    return int(parsed.timestamp() * 1000)


def _origin_target(session_id: str | None) -> tuple[str, str, str | None, str]:
    if not session_id:
        raise ValueError("origin delivery requires the originating session")
    host = sys.modules.get("api_server") or sys.modules.get("agent.api_server")
    service = (
        host._get_session_service()
        if host and hasattr(host, "_get_session_service")
        else None
    )
    session = service.get_session(session_id) if service else None
    config = getattr(session, "config", None) or {}
    channel = config.get("channel")
    target = config.get("channel_chat_id")
    if not isinstance(channel, str) or not isinstance(target, str):
        raise ValueError("the originating session is not an IM conversation")
    return channel, target, None, "当前会话"


def check_review_project(project_id: str | None) -> None:
    """Validate the explicit project before preview and again at confirmation.

    Args:
        project_id: Optional project chosen for a recurring briefing.

    Raises:
        ValueError: Invalid, missing or incompatible with the session pin.
    """
    if project_id is None:
        return
    from src.projects.session import current
    from src.projects.shared import get_store
    from src.scheduled_research.models import validate_project_target

    validate_project_target(project_id)
    session = current()
    if session:
        session.check_target(project_id)
    project = get_store().get_project(project_id)
    if project is None or project.project_id != project_id:
        raise ValueError("Review project unavailable. Select an existing project and request a new proposal.")


def build_job_from_draft(
    draft: Mapping[str, Any],
    *,
    session_id: str | None = None,
    now_ms: int | None = None,
) -> ScheduledResearchJob:
    """Validate the public draft and build a persisted-model job."""
    now = int(time.time() * 1000) if now_ms is None else now_ms
    draft_id = str(draft.get("id") or "") or None
    if draft_id is not None:
        if is_system_job_id(draft_id):
            raise ValueError(
                f"job id {draft_id!r} is reserved for protected system jobs; "
                "the 'system:' prefix cannot be authored"
            )
        if not is_safe_job_id(draft_id):
            raise ValueError(JOB_ID_RULE_MESSAGE)
    title = str(draft.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")
    source = draft.get("source")
    schedule_spec = draft.get("schedule")
    delivery_spec = draft.get("delivery") or {"mode": "in_app"}
    if not isinstance(source, Mapping) or not isinstance(schedule_spec, Mapping):
        raise ValueError("source and schedule must be objects")
    if not isinstance(delivery_spec, Mapping):
        raise ValueError("delivery must be an object")

    source_type = str(source.get("kind") or "prompt")
    job_id = draft_id or f"sr-{uuid.uuid4().hex[:12]}"
    expression = str(schedule_spec.get("expression") or "").strip()
    if source_type == "prompt":
        prompt = str(source.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("source.prompt is required")
        job = _prompt_job(job_id, title, prompt, expression, schedule_spec.get("timezone"), now)
    elif source_type == "playbook":
        playbook_slug = str(source.get("playbook_slug") or "").strip()
        if not playbook_slug:
            raise ValueError("source.playbook_slug is required")
        playbook = get_playbook(playbook_slug)
        variables = source.get("variables") or {}
        if not isinstance(variables, Mapping):
            raise ValueError("source.variables must be an object")
        # Missing timezone inherits the template. An explicit null requests UTC.
        overrides = {"timezone": schedule_spec["timezone"]} if "timezone" in schedule_spec else {}
        job = playbook.to_job(
            job_id=job_id, schedule=expression, variables=variables, now_ms=now, **overrides,
        )
        job.title = title
    else:
        raise ValueError("source.kind must be 'prompt' or 'playbook'")

    job.project_id = draft.get("project_id")
    check_review_project(job.project_id)
    return _configure_job(job, _parse_end_at(draft.get("end_at")), delivery_spec, session_id=session_id)


def _prompt_job(job_id, title, prompt, expression, timezone, now, *, next_run_at=None, config=None):
    """Validate cadence and choose the first trigger for both authoring surfaces."""
    validate_schedule(expression)
    interval = is_interval_schedule(expression)
    if interval:
        validate_timezone_shape(timezone)
    else:
        validate_timezone(timezone)
    if next_run_at is None:
        next_run_at = next_due(expression, now, timezone) if timezone is not None and not interval else now
    return ScheduledResearchJob(
        id=job_id, title=title, prompt=prompt, schedule=expression, timezone=timezone,
        next_run_at=next_run_at, created_at=now, status=JobStatus.PENDING, config=config or {},
    )


def _configure_job(job, end_at, delivery_spec, *, session_id=None, direct=None, password_check=None):
    """Apply expiry and delivery rules. Only HTTP callers may supply a direct address."""
    now = job.created_at
    if end_at is not None and end_at <= now:
        raise ValueError("end_at must be in the future")
    if end_at is not None and job.next_run_at > end_at:
        raise ValueError("the first scheduled run occurs after end_at")

    mode = str(delivery_spec.get("mode") or "in_app")
    delivery_channel = delivery_target = target_ref = target_label = None
    if direct is not None:
        delivery_channel, delivery_target = direct
        delivery_channel = (delivery_channel or "").strip() or None
        delivery_target = (delivery_target or "").strip() or None
        if not delivery_channel:
            delivery_target = None
        elif not delivery_target:
            raise ValueError("delivery_target is required when delivery_channel is set")
    elif mode == "configured":
        target_ref = str(delivery_spec.get("target_ref") or "").strip()
        if not target_ref:
            raise ValueError("delivery.target_ref is required for configured delivery")
        target = resolve_delivery_target(target_ref)
        delivery_channel, delivery_target = target.channel, target.target
        target_label = target.label
    elif mode == "origin":
        delivery_channel, delivery_target, target_ref, target_label = _origin_target(
            session_id
        )
    elif mode != "in_app":
        raise ValueError("delivery.mode must be 'in_app', 'origin', or 'configured'")

    delivery_format = delivery_spec.get("format")
    protect_pdf = delivery_spec.get("protect_pdf", False)
    if not isinstance(protect_pdf, bool):
        raise ValueError("delivery.protect_pdf must be a boolean")
    if delivery_format not in (None, "html", "pdf"):
        raise ValueError("delivery.format must be 'html', 'pdf', or null")
    if delivery_format is not None and delivery_channel != "email":
        raise ValueError("delivery.format is supported only for email delivery")
    if protect_pdf and delivery_format != "pdf":
        raise ValueError("delivery.protect_pdf requires PDF email delivery")
    if protect_pdf and not (password_check or email_pdf_password_configured)():
        raise ValueError("PDF protection requested but no PDF password is configured")

    job.end_at = end_at
    job.delivery_channel = delivery_channel
    job.delivery_target = delivery_target
    job.delivery_target_ref = target_ref
    job.delivery_target_label = target_label
    job.delivery_format = delivery_format
    job.protect_pdf = protect_pdf
    return job
