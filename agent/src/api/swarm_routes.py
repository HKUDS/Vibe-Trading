"""Swarm HTTP routes.

Mounted by ``agent/api_server.py`` via ``register_swarm_routes(app, ...)``.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse


def _recover_lead_archives() -> None:
    _get_swarm_store().recover_desk_runs()


def _get_swarm_store():
    """Open the archive used by Desk and historical Swarm routes."""
    from src.run_store.store import SwarmStore, swarm_runs_root

    return SwarmStore(swarm_runs_root())


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

AuthDep = Callable[..., Awaitable[Any] | Any]


def register_swarm_routes(
    app: FastAPI,
    require_auth: AuthDep | None = None,
    require_event_stream_auth: AuthDep | None = None,
) -> None:
    """Mount the swarm routes onto ``app``.

    Resolves ``require_auth`` and ``require_event_stream_auth`` from the host
    ``api_server`` module via ``sys.modules`` when not passed explicitly.
    """
    import sys as _sys

    host = _sys.modules.get("api_server") or _sys.modules.get("agent.api_server")
    if host is None:
        raise RuntimeError(
            "register_swarm_routes: api_server module not in sys.modules; "
            "ensure api_server is imported before calling this function"
        )

    if require_auth is None:
        require_auth = host.require_auth
    if require_event_stream_auth is None:
        require_event_stream_auth = host.require_event_stream_auth

    host_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_desk_recovery(application):
        async with host_lifespan(application) as state:
            await asyncio.to_thread(_recover_lead_archives)
            yield state

    app.router.lifespan_context = lifespan_with_desk_recovery

    def _host_validate_path_param(value: str, kind: str) -> None:
        h = _sys.modules.get("api_server") or _sys.modules.get("agent.api_server")
        h._validate_path_param(value, kind)

    # --- Routes ---

    @app.get("/swarm/presets", dependencies=[Depends(require_auth)])
    async def list_swarm_presets():
        """List Desk presets.

        Authenticated for the same reason as ``/skills``: the preset inventory
        describes configured agent capabilities and should not be readable by a
        peer that cannot start a swarm run.
        """
        from src.swarm.presets import list_presets

        return list_presets()

    @app.post("/swarm/runs", dependencies=[Depends(require_auth)])
    def create_swarm_run(payload: dict):
        """Start a lead Desk run using the historical Swarm URL."""
        from src.api.desk_routes import launch_from_payload

        return launch_from_payload(payload, compatibility=True)

    @app.post("/api/desk/runs/{run_id}/retry", dependencies=[Depends(require_auth)])
    @app.post("/swarm/runs/{run_id}/retry", dependencies=[Depends(require_auth)])
    def retry_desk_run(run_id: str, resume: bool = False):
        """Fork a terminal run, optionally retaining verified completed work."""
        from src.desk.checkpoint import retry_run
        from src.tools.redaction import redact_text

        _host_validate_path_param(run_id, "run_id")
        store = _get_swarm_store()
        try:
            new_id = retry_run(store, run_id, resume=resume)
            run = store.load_run(new_id)
        except LookupError as exc:
            raise HTTPException(404, detail="Run or checkpoint not found") from exc
        except ValueError as exc:
            raise HTTPException(409, detail=redact_text(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, detail="Cannot read or verify the run checkpoint") from exc
        return {"id": new_id, "run_id": new_id, "status": run.status.value, "preset_name": run.preset_name,
                "kind": "desk", "retry_source": run_id, "resume": resume}

    @app.get("/swarm/runs", dependencies=[Depends(require_auth)])
    async def list_swarm_runs(limit: int = Query(20, ge=1, le=100)):
        """List swarm runs newest first with projected status."""
        from src.desk.entry import desk_card_fields

        store = _get_swarm_store()
        runs = store.list_runs(limit=limit)
        items = []
        for r in runs:
            reconciled = store.reconcile_run(r, write=False)
            items.append(
                {
                    "id": reconciled.id,
                    "preset_name": reconciled.preset_name,
                    "status": reconciled.status.value,
                    "is_stale": store.is_run_stale(reconciled),
                    "created_at": reconciled.created_at,
                    "completed_at": reconciled.completed_at,
                    "task_count": len(reconciled.tasks),
                    **desk_card_fields(store, reconciled),
                    "completed_count": sum(
                        1 for t in reconciled.tasks if t.status.value == "completed"
                    ),
                }
            )
        return items

    @app.get("/swarm/runs/{run_id}", dependencies=[Depends(require_auth)])
    async def get_swarm_run(run_id: str):
        """Return swarm run detail with projected run and task statuses."""
        _host_validate_path_param(run_id, "run_id")
        store = _get_swarm_store()
        loaded = store.load_run(run_id)
        if not loaded:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

        if loaded.kind == "desk":
            loaded = store.recover_desk_run(run_id) or loaded
        run = store.reconcile_run(loaded, write=False)

        from src.api.desk_routes import _read_run_definition_snapshot, _run_definition_metadata, _run_step_labels
        from src.desk.entry import desk_card_fields
        from src.run_store.models import public_model_metadata, public_provider_metadata
        from src.run_store.serialization import serialize_task
        from src.tools.desk_runs_tool import desk_run_payload, read_lead_view

        desk_fields: dict[str, Any] = {**desk_card_fields(store, run)}
        lead = read_lead_view(run_id) if run.kind == "desk" else None
        if lead is not None:
            desk_fields.update(
                kind="desk", definition_id=run.preset_name, display_name=lead.title,
                lead={**desk_run_payload(lead, store), "report_markdown": lead.report_markdown},
            )
        elif run.kind == "desk":
            definition_snapshot = _read_run_definition_snapshot(store, run_id)
            desk_fields.update(_run_definition_metadata(definition_snapshot))
            desk_fields["desk_steps"] = _run_step_labels(definition_snapshot, run)
        checkpoint = store.run_dir(run.id) / "checkpoint.json"
        ready = run.status.value not in ("pending", "running")
        compatible = (lead is not None and checkpoint.is_file() and not checkpoint.is_symlink()) or (
            run.kind != "desk" and bool(run.agents and run.tasks)
        )
        # Preserve the original wire format for completed classic reports.
        if run.kind == "desk" or run.status.value != "completed" or run.report_is_partial:
            can_retry = compatible
            if ready and not compatible and run.kind != "desk":
                from src.desk.definitions import list_definition_ids

                names = {run.preset_name, f"user/{run.preset_name}", f"builtin/{run.preset_name}"}
                can_retry = not names.isdisjoint(list_definition_ids())
            desk_fields.update(
                can_resume=ready and compatible and (run.status.value != "completed" or run.report_is_partial),
                can_retry=ready and can_retry,
            )
        return {
            "id": run.id,
            "preset_name": run.preset_name,
            "status": run.status.value,
            "is_stale": store.is_run_stale(run),
            "user_vars": run.user_vars,
            "agents": [a.model_dump() for a in run.agents],
            "tasks": [
                {
                    **serialize_task(t),
                    # Keep the existing REST field while sharing the public
                    # serializer used by the other swarm read paths.
                    "worker_iterations": getattr(t, "worker_iterations", 0),
                }
                for t in run.tasks
            ],
            "created_at": run.created_at,
            "completed_at": run.completed_at,
            "final_report": run.final_report,
            "report_is_partial": run.report_is_partial,
            **desk_fields,
            # Key names AND value policy mirror the MCP run payload
            # (mcp_server._run_to_dict): provider/model pass through the same
            # public-metadata gate on read, so a run.json written before that
            # gate existed cannot leak an endpoint- or credential-shaped string
            # to a browser client. Totals come from the reconciled run, so a
            # never-run run reports int 0 totals and token_source None.
            "total_input_tokens": run.total_input_tokens,
            "total_output_tokens": run.total_output_tokens,
            "provider": public_provider_metadata(run.provider),
            "model": public_model_metadata(run.model),
            "token_source": run.token_source,
        }

    @app.get(
        "/swarm/runs/{run_id}/events",
        dependencies=[Depends(require_event_stream_auth)],
    )
    async def swarm_run_events(
        run_id: str,
        request: Request,
        last_index: int = Query(0, ge=0),
        last_event_id: int | None = Header(None, alias="Last-Event-ID", ge=0),
    ):
        """SSE stream for a swarm run."""
        _host_validate_path_param(run_id, "run_id")
        store = _get_swarm_store()
        if not store.load_run(run_id):
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

        async def event_stream():
            # Browser EventSource reconnects with Last-Event-ID. Keep the
            # existing query parameter for non-browser and older clients.
            idx = last_event_id if last_event_id is not None else last_index
            while True:
                if await request.is_disconnected():
                    break
                run = store.load_run(run_id)
                if not run:
                    yield 'event: done\ndata: {"status": "missing"}\n\n'
                    break
                if run.kind == "desk":
                    run = store.recover_desk_run(run_id) or run
                reconciled, recovery = store.project_run(run)
                if recovery is not None:
                    journal = store.read_events(run_id)
                    if all(evt.type != recovery.type for evt in journal):
                        journal.append(recovery)
                    events = journal[idx:]
                else:
                    events = store.read_events(run_id, after_index=idx)
                for evt in events:
                    idx += 1
                    yield f"id: {idx}\nevent: {evt.type}\ndata: {json.dumps(evt.model_dump(), ensure_ascii=False)}\n\n"
                if reconciled.status.value in ("completed", "failed", "cancelled"):
                    yield f'event: done\ndata: {{"status": "{reconciled.status.value}"}}\n\n'
                    break
                await asyncio.sleep(2)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.post("/swarm/runs/{run_id}/cancel", dependencies=[Depends(require_auth)])
    async def cancel_swarm_run(run_id: str):
        """Cancel an active swarm run."""
        _host_validate_path_param(run_id, "run_id")
        from src.desk.entry import cancel_swarm_run as cancel_run
        from src.run_store.store import _RunStateLockError

        store = _get_swarm_store()
        try:
            cancelled = cancel_run(store, run_id, raise_lock_errors=True)
        except _RunStateLockError as exc:
            # The store currently uses one exception class for timeout, reentry and open failures.
            if str(exc) == "Could not acquire swarm run state lock: timed out; retry the operation":
                raise HTTPException(503, detail={
                    "code": "swarm_cancel_lock_retry", "message": "Swarm run state lock is busy. Retry cancellation.",
                }) from exc
            if str(exc) == "Cannot re-enter a swarm run state lock on the same thread":
                detail = {"code": "swarm_cancel_lock_reentry", "message": str(exc)}
            else:
                detail = {
                    "code": "swarm_cancel_lock_unavailable",
                    "message": "Swarm run state lock could not be opened or was invalid.",
                }
            raise HTTPException(500, detail=detail) from exc
        if not cancelled:
            raise HTTPException(status_code=404, detail=f"No active run {run_id}")
        return {"status": "cancelled"}
