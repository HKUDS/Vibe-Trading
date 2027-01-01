"""Session reads, thread paging and server-sent events."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.api.session_http import (
    ModelSelectionResponse,
    SessionResponse,
    existing_session,
    model_selection_response,
    session_service,
)
from src.api.session_prices import observed_prices
from src.api.session_files import written_output
from src.session.thread_display import display_item, display_page


logger = logging.getLogger(__name__)


class SessionSearchRequest(BaseModel):
    """Bound the indexed query and the number of navigation results."""
    q: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=20, ge=1, le=50)


class MessageResponse(BaseModel):
    """Stored chat message."""
    message_id: str
    session_id: str
    role: str
    content: str
    created_at: str
    linked_attempt_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class ThreadPageResponse(BaseModel):
    """One page of a session's conversation thread, as display items."""
    session_id: str
    items: List[Dict[str, Any]]
    has_more: bool
    cursor: int = Field(..., description="Highest seq in the thread; pass it as the event stream's cursor to continue live")


# Upper bound on one page of the thread endpoint.
MAX_THREAD_PAGE = 500


_PROPOSAL_TOOL_NAME = "propose_mandate_profiles"
_PROPOSAL_ID_RE = re.compile(r'"proposal_id"\s*:\s*"(mp_[0-9a-f]{32})"')
_SCHEDULED_PROPOSAL_TOOL_NAME = "scheduled_research"
_SCHEDULED_PROPOSAL_ID_RE = re.compile(
    r'"proposal_id"\s*:\s*"(srp_[0-9a-f]{32})"'
)


def _load_full_proposal(proposal_id: str) -> Optional[Dict[str, Any]]:
    """Reload a persisted mandate proposal by id, broker-agnostic."""
    try:
        from src.live.paths import live_root

        for proposal_path in live_root().glob(f"*/proposals/{proposal_id}.json"):
            try:
                data = json.loads(proposal_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict) and data.get("type") == "mandate.proposal":
                return data
    except Exception:  # pragma: no cover - relay must never break the stream
        logger.debug("mandate.proposal reload failed for %s", proposal_id, exc_info=True)
    return None


def _mandate_proposal_frame_from_tool_result(event: Any) -> Optional[str]:
    """Build a mandate.proposal SSE frame from a propose-tool tool_result."""
    data = getattr(event, "data", None)
    if (
        not isinstance(data, dict)
        or getattr(event, "event_type", None) != "item.completed"
        or data.get("kind") not in {"tool.completed", "tool.failed"}
    ):
        return None
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    if item.get("name") != _PROPOSAL_TOOL_NAME or item.get("status") != "ok":
        return None
    match = _PROPOSAL_ID_RE.search(str(item.get("content") or ""))
    if not match:
        return None
    proposal = _load_full_proposal(match.group(1))
    if proposal is None:
        return None

    from src.session.events import SSEEvent

    frame = SSEEvent(
        event_type="mandate.proposal",
        data=proposal,
        session_id=getattr(event, "session_id", "") or "",
    )
    return frame.to_sse()


def _scheduled_proposal_frame_from_tool_result(event: Any) -> Optional[str]:
    """Build a deterministic scheduled-research confirmation SSE frame."""
    data = getattr(event, "data", None)
    if (
        not isinstance(data, dict)
        or getattr(event, "event_type", None) != "item.completed"
        or data.get("kind") not in {"tool.completed", "tool.failed"}
    ):
        return None
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    if item.get("name") != _SCHEDULED_PROPOSAL_TOOL_NAME or item.get("status") != "ok":
        return None
    match = _SCHEDULED_PROPOSAL_ID_RE.search(str(item.get("content") or ""))
    if not match:
        return None
    try:
        from src.scheduled_research.proposals import load_proposal

        proposal = load_proposal(match.group(1))
    except Exception:  # pragma: no cover - relay must never break the stream
        logger.debug("scheduled proposal reload failed", exc_info=True)
        return None
    from src.session.events import SSEEvent

    return SSEEvent(
        event_type="scheduled_research.proposal",
        data=proposal,
        session_id=getattr(event, "session_id", "") or "",
    ).to_sse()


_LIVE_ACTION_ID_RE = re.compile(r'"audit_id"\s*:\s*"(la_[0-9a-zA-Z]+)"')


def _load_live_action_record(audit_id: str) -> Optional[Dict[str, Any]]:
    """Reload a redacted live-action record from the ledger by audit_id."""
    try:
        from src.live.paths import live_root

        ledger = live_root() / "audit.jsonl"
        if not ledger.exists():
            return None
        for line in reversed(ledger.read_text(encoding="utf-8").splitlines()):
            if audit_id not in line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("audit_id") == audit_id:
                return record
    except Exception:  # pragma: no cover - relay must never break the stream
        logger.debug("live.action reload failed for %s", audit_id, exc_info=True)
    return None


def _live_action_frame_from_tool_result(event: Any) -> Optional[str]:
    """Build a live.action SSE frame from an order-guard tool_result."""
    data = getattr(event, "data", None)
    if (
        not isinstance(data, dict)
        or getattr(event, "event_type", None) != "item.completed"
        or data.get("kind") not in {"tool.completed", "tool.failed"}
    ):
        return None
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    preview = str(item.get("content") or "")
    if '"live_action"' not in preview:
        return None
    match = _LIVE_ACTION_ID_RE.search(preview)
    if not match:
        return None
    record = _load_live_action_record(match.group(1))
    if record is None:
        return None

    from src.session.events import SSEEvent

    frame = SSEEvent(
        event_type="live.action",
        data=record,
        session_id=getattr(event, "session_id", "") or "",
    )
    return frame.to_sse()


_SESSION_PROJECT_KEY = '"session_project":'


def project_change_from_tool_item(item: Any) -> Optional[Dict[str, Any]]:
    """The attach change a ``project_write`` result reports, or None.

    The tool reply carries it as its first field, ``session_project``
    (#2518), so it survives a reply cut by the tool-result cap. The object
    is decoded as JSON, never matched by pattern, so a project name holding
    braces or quotes still reads.

    Args:
        item: A display item (thread page or ``item.completed`` payload).

    Returns:
        ``{from, to, pinned, reason, name, message}``, or None.
    """
    if not isinstance(item, dict) or item.get("name") != "project_write":
        return None
    if item.get("status") not in (None, "ok"):
        return None
    content = str(item.get("content") or "")
    start = content.find(_SESSION_PROJECT_KEY)
    if start < 0:
        return None
    index = start + len(_SESSION_PROJECT_KEY)
    while index < len(content) and content[index].isspace():
        index += 1
    try:
        change, _ = json.JSONDecoder().raw_decode(content, index)
    except ValueError:
        return None
    return change if isinstance(change, dict) and "to" in change else None


def _project_attached_frame_from_tool_result(event: Any) -> Optional[str]:
    """Build a project.attached SSE frame from a project_write result that changed the attach.

    Relaying from the stored result keeps the frame tied to the tool result;
    the thread page carries the same change as ``project_change`` so a
    reloaded chat rebuilds the line from history.
    """
    data = getattr(event, "data", None)
    if (
        not isinstance(data, dict)
        or getattr(event, "event_type", None) != "item.completed"
        or data.get("kind") != "tool.completed"
    ):
        return None
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    change = project_change_from_tool_item(item)
    if change is None:
        return None

    from src.session.events import SSEEvent

    frame = SSEEvent(
        event_type="project.attached",
        data={**change, "turn_id": item.get("turn_id")},
        session_id=getattr(event, "session_id", "") or "",
    )
    return frame.to_sse()


async def _session_list_changes(bus):
    """Announce dirtiness only. Each client reads its own authorized snapshot."""
    loop = asyncio.get_running_loop()
    pending = asyncio.Event()

    def changed(event):
        if event.event_type in {
            "session.created", "session.forked", "sessions.changed", "message.received",
            "run.completed", "run.failed", "run.cancelled",
        }:
            loop.call_soon_threadsafe(pending.set)

    bus.add_listener(changed)
    try:
        # Subscribe before asking for a new snapshot, including on reconnect.
        # No thread data, titles, session IDs or memory travel on this stream.
        pending.set()
        while True:
            try:
                await asyncio.wait_for(pending.wait(), timeout=bus.heartbeat_interval_s)
            except asyncio.TimeoutError:
                yield "event: heartbeat\ndata: {}\n\n"
                continue
            pending.clear()
            yield "event: sessions.changed\ndata: {}\n\n"
    finally:
        bus.remove_listener(changed)


def register_session_reads(app: FastAPI, host) -> None:
    """Register reads with the host authentication dependencies."""
    @app.get("/sessions", response_model=List[SessionResponse], dependencies=[Depends(host.require_auth)])
    async def list_sessions(
        limit: int = Query(50, ge=1, le=200), archived: bool = False, offset: int = Query(0, ge=0)
    ):
        """List sessions."""
        svc = session_service(host)
        # The limit is applied after reading and sorting every session.json.
        # Keep the singleton lookup above on the loop, but not the disk scan.
        sessions = await asyncio.to_thread(svc.list_sessions, limit=limit, archived=archived, offset=offset)
        return [SessionResponse.model_validate(session) for session in sessions]

    @app.get("/sessions/list/changes", dependencies=[Depends(host.require_event_stream_auth)])
    async def session_list_changes():
        """Invalidate the session list on this host's other connected clients."""
        return StreamingResponse(
            _session_list_changes(session_service(host).event_bus),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/sessions/search", dependencies=[Depends(host.require_auth)])
    def search_sessions(request: SessionSearchRequest):
        """Search indexed messages without exposing their contents.

        Args:
            request: Search phrase and maximum distinct sessions.

        Returns:
            Navigation fields only, in relevance order.
        """
        from src.session.search import get_shared_index

        query = request.q.strip()
        if not query:
            return []
        matches = get_shared_index().search(query, max_sessions=request.limit)
        return [{"session_id": match.session_id, "title": match.title} for match in matches]

    @app.get("/sessions/{session_id}", response_model=SessionResponse, dependencies=[Depends(host.require_auth)])
    async def get_session(session_id: str):
        """Get one session by id."""
        host._validate_path_param(session_id, "session_id")
        _, session = existing_session(host, session_id)
        return SessionResponse.model_validate(session)

    @app.get(
        "/sessions/{session_id}/model",
        response_model=ModelSelectionResponse,
        dependencies=[Depends(host.require_auth)],
    )
    async def get_session_model(session_id: str):
        """Return the model the session's next turn asks for."""
        host._validate_path_param(session_id, "session_id")
        svc, session = existing_session(host, session_id)
        return model_selection_response(svc, session)

    @app.get("/sessions/{session_id}/pending-inputs", dependencies=[Depends(host.require_auth)])
    async def list_pending_inputs(session_id: str):
        """List the messages waiting to join a session's conversation, oldest first."""
        host._validate_path_param(session_id, "session_id")
        svc, _ = existing_session(host, session_id)
        return {"session_id": session_id, "items": svc.list_pending_inputs(session_id)}

    @app.get("/sessions/{session_id}/messages", response_model=List[MessageResponse], dependencies=[Depends(host.require_auth)])
    async def get_messages(session_id: str, limit: int = Query(100, ge=1, le=1000)):
        """List messages for a session."""
        host._validate_path_param(session_id, "session_id")
        svc = session_service(host)
        messages = svc.get_messages(session_id, limit=limit)
        return [
            MessageResponse(
                message_id=m.message_id,
                session_id=m.session_id,
                role=m.role,
                content=m.content,
                created_at=m.created_at,
                linked_attempt_id=m.linked_attempt_id,
                metadata=m.metadata if m.metadata else None,
            )
            for m in messages
        ]

    @app.get(
        "/sessions/{session_id}/thread",
        response_model=ThreadPageResponse,
        dependencies=[Depends(host.require_auth)],
    )
    async def get_thread(
        session_id: str,
        after: int = Query(0, ge=0, description="Return items with seq greater than this"),
        before: Optional[int] = Query(None, ge=1, description="Return the newest items with seq below this"),
        limit: int = Query(200, ge=1, le=MAX_THREAD_PAGE),
    ):
        """Return a session's thread as display items, paged by seq.

        The items are what ``thread.jsonl`` records, in the client view of
        ``display_item``: tool results as delivered (redacted), tool-call
        arguments redacted, and no model-only envelopes or state records.
        Pre-thread sessions are migrated on first access, so this route uses
        the same canonical log for archived and newly recorded sessions.
        """
        host._validate_path_param(session_id, "session_id")
        svc, _session = existing_session(host, session_id)
        items = await asyncio.to_thread(svc.store.thread_log(session_id).read)
        page = display_page(items, after=after, before=before, limit=limit)
        runs = {it.turn_id: it.get("run_dir") for it in items if it.type == "turn_end"}
        remaining = 8
        for view in reversed(page["items"]):
            if view.get("name") in {"write_file", "edit_file"}:
                output = await asyncio.to_thread(written_output, svc, session_id, view, runs.get(view["turn_id"]))
                if output:
                    view["written_output"] = dict(output[0], session_id=session_id)
            if remaining and view.get("name") == "get_market_data" and view.get("status") == "ok":
                remaining -= 1
                prices = await asyncio.to_thread(observed_prices, svc, session_id, view)
                if prices:
                    view["observed_prices"] = prices
            change = project_change_from_tool_item(view)
            if change is not None:
                view["project_change"] = change
        return ThreadPageResponse(session_id=session_id, **page)

    @app.get("/sessions/{session_id}/outputs/{seq}/{digest}", dependencies=[Depends(host.require_auth)])
    def download_output(session_id: str, seq: int, digest: str):
        """Revalidate a recorded output, never accept a download path from chat or the client."""
        from urllib.parse import quote

        host._validate_path_param(session_id, "session_id")
        svc, _ = existing_session(host, session_id)
        items = svc.store.thread_log(session_id).read()
        row = next((it for it in items if it.seq == seq and it.type == "tool_result"), None)
        if row:
            directory = next((it.get("run_dir") for it in items
                              if it.type == "turn_end" and it.turn_id == row.turn_id), None)
            output = written_output(svc, session_id, display_item(row), directory)
            if output and output[0]["sha256"] == digest:
                name = quote(output[0]["filename"], safe="")
                return Response(output[1], media_type="application/octet-stream", headers={
                    "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                })
        raise HTTPException(404, "Output unavailable or changed. Refresh the session and verify the original write.")

    @app.get("/sessions/{session_id}/events", dependencies=[Depends(host.require_event_stream_auth)])
    async def session_events(
        session_id: str,
        request: Request,
        last_event_id: Optional[str] = Query(None, alias="Last-Event-ID"),
        replay: Optional[str] = Query(None),
        cursor: Optional[int] = Query(None, ge=0),
    ):
        """SSE stream for the durable item and run event vocabulary.

        The thread sequence is the only resume cursor. A durable
        ``Last-Event-ID`` such as ``item-42`` is converted to the same cursor,
        and completed items are replayed from ``thread.jsonl``.
        """
        host._validate_path_param(session_id, "session_id")
        svc, session = existing_session(host, session_id)

        header_id = request.headers.get("Last-Event-ID")
        event_id = header_id or last_event_id
        replay_active = (replay or "").lower() == "active"
        replay_all = False
        running_attempt = None
        if replay_active and not event_id and session.last_attempt_id:
            attempt = svc.store.get_attempt(session_id, session.last_attempt_id)
            attempt_status = getattr(attempt.status, "value", attempt.status) if attempt else None
            replay_all = attempt_status == "running"
            if replay_all:
                running_attempt = attempt

        async def event_generator():
            async for event in svc.thread_events.stream(
                session_id,
                cursor=cursor,
                last_event_id=event_id,
                replay_all=replay_all,
                active_turn_id=running_attempt.attempt_id if running_attempt is not None else None,
            ):
                if await request.is_disconnected():
                    break
                if event.event_type == "item.completed":
                    item = event.data.get("item")
                    if isinstance(item, dict) and item.get("name") in {"write_file", "edit_file"}:
                        output = await asyncio.to_thread(written_output, svc, session_id, item)
                        if output:
                            projected = {**item, "written_output": dict(output[0], session_id=session_id)}
                            event = replace(event, data={**event.data, "item": projected})
                    if isinstance(item, dict) and item.get("name") == "get_market_data":
                        prices = await asyncio.to_thread(observed_prices, svc, session_id, item)
                        if prices:
                            event = replace(event, data={**event.data, "item": {**item, "observed_prices": prices}})
                yield event.to_sse()
                relayed = _mandate_proposal_frame_from_tool_result(event)
                if relayed is not None:
                    yield relayed
                scheduled_relay = _scheduled_proposal_frame_from_tool_result(event)
                if scheduled_relay is not None:
                    yield scheduled_relay
                live_action = _live_action_frame_from_tool_result(event)
                if live_action is not None:
                    yield live_action
                attached = _project_attached_frame_from_tool_result(event)
                if attached is not None:
                    yield attached

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
