"""Read-only automation snapshots and authenticated user controls."""

import sqlite3
from typing import Literal, Optional

from fastapi import Body, Depends, HTTPException, Query

from src.api.security import require_settings_write_auth


def register_automation_routes(app, require_auth, get_store, response):
    """Mount the automation controls beside scheduled research.

    Args:
        app: FastAPI application.
        require_auth: Read authorization dependency.
        get_store: Live research store accessor.
        response: Public research response adapter.
    """

    from src.api.inbox_routes import register

    from src.api import notification_routes

    register(app, require_auth)
    notification_routes.register(app, require_auth)

    @app.put("/scheduled-runs/status", dependencies=[Depends(require_auth), Depends(require_settings_write_auth)])
    async def set_research_pause(paused: bool = Body(embed=True, strict=True)):
        from src.scheduled_research.service import scheduler_status

        try:
            state = scheduler_status()
            if not state["enabled"] or not state["running"]:
                raise HTTPException(409, "Scheduler unavailable")
            get_store().set_research_paused(paused)
            return scheduler_status()
        except (OSError, sqlite3.Error) as exc:
            raise HTTPException(503, "Cannot access scheduler preferences") from exc

    @app.post("/scheduled-runs/{job_id}/automation", dependencies=[Depends(require_auth), Depends(require_settings_write_auth)])
    async def change_research(job_id: str, action: Literal["pause", "resume", "retry"], revision: str | None = None):
        from src.api.scheduled_guards import guard_system_job_mutation
        from src.scheduling.automation import change_research as change

        store = get_store()
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404)
        guard_system_job_mutation(job.id, job.source_type)
        try:
            job = change(store, job_id, action, expected_revision=revision)
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        return response(job)

    @app.get("/api/automations", dependencies=[Depends(require_auth)])
    def automation_state(key: Optional[str] = None, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        from src.scheduling.automation import _task_revision, snapshot

        from src.scheduled_research.service import scheduler_status

        state = snapshot(key, offset=offset, limit=limit)
        for task in state["tasks"]:
            task["revision"] = _task_revision(task)
        return {**state, "research": scheduler_status()}

    @app.post("/api/automations", dependencies=[Depends(require_settings_write_auth)], status_code=202)
    def automation_action(key: str, action: str, revision: str | None = None):
        from src.scheduling.automation import control

        try:
            if not key.startswith(("paper:", "thesis:")):
                raise ValueError("invalid_task")
            control(key, action, expected_revision=revision)
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        return {"accepted": True}
