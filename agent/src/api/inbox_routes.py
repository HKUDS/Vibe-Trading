"""Local owner-facing financial tasks, event decisions and worker control."""

from typing import Literal

from fastapi import Depends, HTTPException, Query, Request

from src.api.security import require_settings_write_auth
from src.research_lab.provenance import evidence_json
from src.scheduling import inbox
from src.scheduling.inbox_worker import control_worker


async def _unambiguous_input(request: Request):
    """Check raw JSON before the parsed request can authorize a task."""
    try:
        evidence_json(await request.body())
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Send valid JSON with each field specified once.") from exc


def register(app, require_auth):
    """Bind the same inbox to the automation page and authenticated clients.

    Args:
        app: API host.
        require_auth: Normal read access.
    """
    read = [Depends(require_auth)]
    write = [*read, Depends(require_settings_write_auth)]
    structured = [*write, Depends(_unambiguous_input)]

    @app.get("/api/inbox", dependencies=read)
    def tasks(
        view: Literal["all", "attention", "active", "history"] = "all",
        offset: int = Query(0, ge=0),
        limit: int = Query(30, ge=1, le=100),
        ticket: str | None = Query(None, min_length=1, max_length=160),
    ):
        return inbox.snapshot(view, offset, limit, ticket_id=ticket)

    @app.post("/api/inbox/tasks", dependencies=structured, status_code=202)
    def submit(request: inbox.Request):
        return {"id": inbox.submit(request)}

    @app.post("/api/inbox/rules", dependencies=structured)
    def subscribe(rule: inbox.Rule):
        return {"id": inbox.subscribe(rule)}

    @app.post("/api/inbox/events", dependencies=structured)
    def ingest(event: inbox.Event):
        try:
            return {"ids": inbox.ingest(event)}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/inbox/worker/{action}", dependencies=write, status_code=202)
    def worker(action: Literal["start", "stop"]):
        from src.config.accessor import get_env_config

        if get_env_config().agent_tuning.vibe_trading_managed_worker:
            raise HTTPException(409, "Use the deployment service manager to control this worker.")
        return {"requested": control_worker(action)}

    @app.post("/api/inbox/items/{key}/steer", dependencies=structured, status_code=202)
    def steer(key: str, direction: inbox.Direction):
        try:
            return {"id": inbox.steer(key, direction)}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/inbox/items/{key}/{action}", dependencies=write)
    def change(key: str, action: Literal["approve", "retry", "cancel", "pause", "resume"]):
        try:
            inbox.change(key, action)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"accepted": True}
