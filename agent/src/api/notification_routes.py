"""Authenticated notification preferences and fixed-content delivery actions."""

from typing import Literal
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.api.security import require_settings_write_auth
from src.channels.delivery import DIRECT, valid_address
from src.channels.targets import list_delivery_targets
from src.config.writer import ConfigNotWritableError, update_channel_section
from src.notifications import links, service, store
from src.notifications.policy import Rule


class Destination(BaseModel):
    """Only the authenticated settings surface may create outbound targets."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    channel: Literal["telegram", "discord", "email", "feishu"]
    label: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=512)
    send_only: bool = False


class Retry(BaseModel):
    """Require express acknowledgement if a duplicate is possible."""

    model_config = ConfigDict(extra="forbid", strict=True)
    confirm_duplicate: bool = False


def _save(updates, clears=()):
    try:
        update_channel_section("delivery_targets", updates, clears=clears)
    except ConfigNotWritableError as exc:
        raise HTTPException(409, "Update delivery targets in the active configuration file") from exc


def register(app, require_auth):
    """Expose notification settings and read-only task history.

    Args:
        app: API application.
        require_auth: Existing authentication dependency.
    """
    read = [Depends(require_auth)]
    write = [*read, Depends(require_settings_write_auth)]

    @app.get("/api/notifications", dependencies=read)
    def history(response: Response, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
        from src.config.loader import load_agent_config

        try:
            channels = load_agent_config(strict=True).channels
        except ValueError as exc:
            raise HTTPException(503, "Check the channel configuration and retry.") from exc
        sections = channels.model_dump(mode="json", by_alias=False)
        response.headers["Cache-Control"] = "private, no-store"
        host = service.status()
        targets = []
        for target in list_delivery_targets(channels=channels):
            if target.channel not in DIRECT | {"feishu"}:
                continue
            section = sections.get(target.channel, {})
            targets.append(dict(
                target.public_dict(),
                send_only=target.send_only,
                route_ready=host["online"] and service.route_ready(target, section),
                test_accepted=host["online"] and service.test_confirmed(target, section),
            ))
        return dict(links.availability(store.snapshot(limit, offset)), targets=targets, host=host)

    @app.get("/api/notifications/events/{event}/result", dependencies=read)
    def open_result(event: str):
        href = links.result(event)
        if href is None:
            raise HTTPException(404, "This result is unavailable. Refresh notification history.",
                                headers={"Cache-Control": "no-store"})
        return JSONResponse({"href": href}, headers={"Cache-Control": "no-store"})

    @app.post("/api/notifications/targets", dependencies=write, status_code=201)
    def create(body: Destination):
        if not valid_address(body.channel, body.target) or body.send_only and body.channel not in DIRECT:
            raise HTTPException(422, "Unsupported channel or invalid destination")
        ref = "notify_" + uuid4().hex
        _save({ref: body.model_dump()})
        return {"ref": ref}

    @app.delete("/api/notifications/targets/{ref}", dependencies=write)
    def remove(ref: str):
        if not any(t.ref == ref for t in list_delivery_targets()):
            raise HTTPException(404, "Unknown destination")
        _save({}, [ref])
        store.remove_target(ref)
        service.wake()
        return {"removed": True}

    @app.post("/api/notifications/rules", dependencies=write)
    def configure(body: Rule):
        try:
            store.configure(body)
        except ValueError as exc:
            raise HTTPException(
                422, "Choose enabled, distinct destinations. Remove changed addresses before adding them again."
            ) from exc
        service.wake()
        return {"saved": True}

    @app.post("/api/notifications/test/{ref}", dependencies=write, status_code=202)
    def test(ref: str):
        try:
            event = store.test_message(ref)
        except ValueError as exc:
            raise HTTPException(422, "Unknown or disabled destination") from exc
        service.wake()
        return {"event": event}

    @app.post("/api/notifications/retry/{delivery}", dependencies=write, status_code=202)
    def retry(delivery: str, body: Retry):
        try:
            store.retry(delivery, body.confirm_duplicate)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        service.wake()
        return {"queued": True}
