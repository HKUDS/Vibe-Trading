"""Shared HTTP session response types and lookup semantics."""

from __future__ import annotations

import asyncio
import logging
from importlib import import_module
from typing import Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.config.accessor import get_env_value


_chat_imported = False


async def prepare_desktop_chat() -> None:
    """Import the chat runtime off the API loop, without creating a client.

    Desktop requests this on the first edit. If the first send overlaps
    it, Python's import lock is waited on by a worker, never by the API loop.
    """
    global _chat_imported
    if _chat_imported or get_env_value("VIBE_TRADING_DESKTOP") != "1":
        return
    try:
        await asyncio.to_thread(import_module, "src.agent.runtime")
        _chat_imported = True
    except Exception:
        # The normal attempt path remains responsible for reporting a failed import.
        logging.getLogger(__name__).warning("Desktop chat preparation failed", exc_info=True)


class ModelSelectionResponse(BaseModel):
    """The model a session's next turn asks for, and where that choice comes from."""
    session_id: str
    source: str = Field(..., description="'session' (its own selection) or 'inherited' (server settings)")
    provider: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    error: Optional[str] = Field(None, description="Why a stored selection is unreadable")
    turn_running: bool = False
    applies_from: str = Field("next_turn", description="A change never reaches a turn already running")


class SessionResponse(BaseModel):
    """Public fields of a session record."""

    model_config = ConfigDict(from_attributes=True)

    session_id: str
    title: str
    status: str
    created_at: str
    updated_at: str
    pinned_at: Optional[str] = None
    last_attempt_id: Optional[str] = None
    forked_from_session_id: Optional[str] = None
    forked_from_turn_id: Optional[str] = None


def session_service(host):
    """Return the session service or raise 501."""
    svc = host._get_session_service()
    if not svc:
        raise HTTPException(status_code=501, detail="Session runtime not enabled")
    return svc


def existing_session(host, session_id: str):
    """Return (service, session) or raise 404."""
    svc = session_service(host)
    session = svc.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    return svc, session


def model_selection_response(svc, session) -> ModelSelectionResponse:
    from src.session.model_selection import effective_model_selection

    attempt = (
        svc.store.get_attempt(session.session_id, session.last_attempt_id)
        if session.last_attempt_id else None
    )
    attempt_status = getattr(attempt.status, "value", attempt.status) if attempt else None
    return ModelSelectionResponse(
        session_id=session.session_id,
        # A pending attempt already holds the session it was sent with.
        turn_running=attempt_status in {"pending", "running"},
        **effective_model_selection(session),
    )
