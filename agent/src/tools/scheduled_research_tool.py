"""Single read-only agent tool for scheduled research and proposals."""

from __future__ import annotations

import json
from typing import Any

from src.agent.tools import BaseTool
from src.channels.targets import list_delivery_targets
from src.scheduled_research.playbooks import list_playbooks
from src.scheduled_research.proposals import propose_cancel, propose_create
from src.scheduled_research.service import default_store, public_job, scheduler_status


class ScheduledResearchTool(BaseTool):
    """Inspect scheduled research or prepare a user-confirmable mutation."""

    name = "scheduled_research"
    description = (
        "Use reports for published result references and setup for redacted configuration checks. Use notifications for recent delivery status without addresses. Use inbox for cross-session task decisions, worker state, US daily close alert checks and research results. Portfolio tasks expose status only. Use status for Paper, Shadow and thesis automation state, optionally by job_id. Inspect scheduled research and prepare create/cancel proposals. This is "
        "the only scheduled-research tool and is READ-ONLY: propose_create and "
        "propose_cancel never change jobs. A human must confirm the proposal in "
        "the current surface before it is committed."
    )
    catalog_summary = (
        "Check the task inbox, scheduled research and playbooks, or draft changes for human confirmation."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "status", "inbox", "notifications", "reports", "setup",
                    "list_jobs",
                    "get_job",
                    "list_playbooks",
                    "propose_create",
                    "propose_cancel",
                    "propose_pause", "propose_resume", "propose_check",
                ],
            },
            "report_offset": {"type": "integer", "minimum": 0, "description": "Use next_offset to list earlier reports with the same report_source."},
            "report_source": {"type": "string", "enum": ["backtest", "portfolio", "desk", "agent", "research", "review"],
                              "description": "Filter reports. For research use run_id and version as research_lab show job_id and report_sha256. For review call project get with project_revision as id."},
            "job_id": {"type": "string", "description": "Exact task ID for controls. Use paper:<id> or thesis:<symbol> for tracking. Check is tracking only."},
            "draft": {
                "type": "object",
                "description": "Create draft; required for propose_create.",
                "additionalProperties": False,
                "properties": {
                    "project_id": {"type": "string", "description": "Optional explicit prj_ ID. Each confirmed run attaches here and saves its briefing as a note."},
                    "title": {"type": "string", "description": "Short job name shown in the job list."},
                    "source": {
                        "type": "object",
                        "description": "What runs: a prompt, or a playbook from list_playbooks.",
                        "properties": {
                            "kind": {"type": "string", "enum": ["prompt", "playbook"]},
                            "prompt": {"type": "string", "description": "Research prompt; for kind=prompt."},
                            "playbook_slug": {"type": "string", "description": "Playbook slug from list_playbooks; for kind=playbook."},
                            "variables": {"type": "object", "description": "Values for the playbook's declared variables; undeclared names are rejected."},
                        },
                        "required": ["kind"],
                    },
                    "schedule": {
                        "type": "object",
                        "description": "When the job runs.",
                        "properties": {
                            "expression": {"type": "string", "description": "5-field cron expression, or an interval in milliseconds."},
                            "timezone": {"type": ["string", "null"], "description": "IANA zone. Omit for playbook default. Null means UTC."},
                        },
                        "required": ["expression"],
                    },
                    "end_at": {
                        "type": ["string", "integer", "null"],
                        "description": "RFC3339 timestamp with offset, or epoch milliseconds.",
                    },
                    "delivery": {
                        "type": "object",
                        "description": "Where results go.",
                        "properties": {
                            "mode": {
                                "type": "string",
                                "enum": ["in_app", "origin", "configured"],
                            },
                            "target_ref": {"type": "string", "description": "Operator-configured delivery target name; required for mode=configured."},
                            "format": {
                                "type": ["string", "null"],
                                "enum": ["html", "pdf", None],
                                "description": "Email only; omit or null for plain text. Destination must be configured or from the origin session.",
                            },
                            "protect_pdf": {
                                "type": "boolean",
                                "description": "Encrypt a PDF Email report using the private channel password configured by the user; never supply the password in a draft.",
                            },
                        },
                        "required": ["mode"],
                    },
                },
                "required": ["title", "source", "schedule", "end_at", "delivery"],
            },
        },
        "required": ["action"],
    }
    repeatable = True
    is_readonly = True

    def __init__(self, default_session_id: str | None = None, **_kwargs: Any) -> None:
        self._default_session_id = default_session_id

    def execute(self, **kwargs: Any) -> str:
        action = str(kwargs.get("action") or "").strip()
        session_id = (
            str(kwargs.get("session_id") or self._default_session_id or "").strip()
            or None
        )
        if action == "setup":
            from src.setup_status import inspect_setup

            payload = inspect_setup()
        elif action == "reports":
            from src.reports.catalog import catalog

            offset = kwargs.get("report_offset", 0)
            if type(offset) is not int or offset < 0:
                raise ValueError("Use a nonnegative integer report_offset.")
            page = catalog(source=kwargs.get("report_source", ""), limit=10, offset=offset)
            # No prompts, account labels, provider addresses, or generated document names.
            fields = ("source", "run_id", "variant", "version", "status", "created_at", "parts")
            payload = {"total": page["total"], "errors": page["errors"], "url": "/reports",
                       "next_offset": offset + 10 if offset + 10 < page["total"] else None,
                       "items": [{k: row[k] for k in (*fields, "study_action", "report_hash_origin", "project_revision") if k in row} for row in page["items"]]}
        elif action == "notifications":
            from src.notifications.store import snapshot as receipts

            history = receipts(limit=10)
            payload = {"pending": history["pending"], "items": [
                {"code": item["id"][:8], "source": item["source"], "kind": item["kind"],
                 "processed": item["processed"],
                 "deliveries": [{k: d[k] for k in ("channel", "state", "error", "confirmed")} for d in item["deliveries"]]}
                for item in history["items"]
            ]}
        elif action == "inbox":
            from src.scheduling.inbox import snapshot

            payload = snapshot(limit=10, for_chat=True)
        elif action == "status":
            from src.scheduling.automation import snapshot

            payload = scheduler_status()
            payload["automation"] = snapshot(kwargs.get("job_id"), limit=10)
            payload["delivery_targets"] = [
                target.public_dict() for target in list_delivery_targets()
            ]
        elif action == "list_jobs":
            payload = {
                "jobs": [
                    public_job(job) for job in default_store().list_jobs(limit=200)
                ]
            }
        elif action == "get_job":
            job_id = str(kwargs.get("job_id") or "").strip()
            job = default_store().get(job_id)
            if job is None:
                raise ValueError(f"scheduled research job {job_id!r} was not found")
            payload = public_job(job)
        elif action == "list_playbooks":
            payload = {"playbooks": [item.to_dict() for item in list_playbooks()]}
        elif action == "propose_create":
            draft = kwargs.get("draft")
            if not isinstance(draft, dict):
                raise ValueError("draft is required for propose_create")
            payload = propose_create(draft, session_id=session_id)
        elif action in ("propose_pause", "propose_resume", "propose_check"):
            from src.scheduled_research.proposals import propose_control

            payload = propose_control(str(kwargs.get("job_id") or ""), action.removeprefix("propose_"), session_id=session_id)
        elif action == "propose_cancel":
            job_id = str(kwargs.get("job_id") or "").strip()
            if not job_id:
                raise ValueError("job_id is required for propose_cancel")
            payload = propose_cancel(job_id, session_id=session_id)
        else:
            raise ValueError(f"unsupported scheduled_research action {action!r}")
        return json.dumps(payload, ensure_ascii=False)
