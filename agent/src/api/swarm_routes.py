"""Swarm HTTP routes.

Mounted by ``agent/api_server.py`` via ``register_swarm_routes(app, ...)``.
"""

from __future__ import annotations

from src.config.accessor import get_env_config

from src.product.tool_policy import ToolPolicy

import json
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

# ---------------------------------------------------------------------------
# Module-level state
# ---------------------------------------------------------------------------

_swarm_runtime = None


def _get_swarm_runtime():
    """Lazy-init SwarmRuntime singleton."""
    global _swarm_runtime
    if _swarm_runtime is not None:
        return _swarm_runtime
    from src.config import load_swarm_agent_config
    from src.swarm.store import SwarmStore, swarm_runs_root
    from src.swarm.runtime import SwarmRuntime

    store = SwarmStore(base_dir=swarm_runs_root())
    # Boot-time / operator-trusted: REST API callers cannot influence the
    # config path. See docs/2026-05-25_swarm_mcp_tools_roadmap.md.
    agent_config = load_swarm_agent_config()
    _swarm_runtime = SwarmRuntime(policy=ToolPolicy.from_config(get_env_config()), store=store, agent_config=agent_config)
    return _swarm_runtime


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

    def _host_validate_path_param(value: str, kind: str) -> None:
        h = _sys.modules.get("api_server") or _sys.modules.get("agent.api_server")
        h._validate_path_param(value, kind)

    def _host_shell_tools_enabled_for_request(request: Request, policy: ToolPolicy) -> bool:
        h = _sys.modules.get("api_server") or _sys.modules.get("agent.api_server")
        return h._shell_tools_enabled_for_request(request, policy=policy)

    # --- Routes ---

    @app.get("/swarm/presets", dependencies=[Depends(require_auth)])
    async def list_swarm_presets():
        """List Swarm YAML presets.

        Authenticated for the same reason as ``/skills``: the preset inventory
        describes configured agent capabilities and should not be readable by a
        peer that cannot start a swarm run.
        """
        from src.swarm.presets import list_presets

        return list_presets()

    @app.post("/swarm/runs", dependencies=[Depends(require_auth)])
    async def create_swarm_run(payload: dict, http_request: Request):
        """Start a compatibility preset or an explicitly selected Desk definition."""
        from src.api.desk_routes import INVALID_DEFINITION_DETAIL, _definition_path
        from src.desk.definitions import InvalidDeskDefinition
        from src.desk.entry import (
            DeskLaunchConfigurationError,
            DeskModelConfigurationError,
            DeskRevisionConflict,
            DeskVariableError,
            start_swarm_run,
        )

        runtime = _get_swarm_runtime()
        preset_name = payload.get("preset_name", "")
        user_vars = payload.get("user_vars", {})
        definition_id = payload.get("definition_id")
        try:
            if definition_id is not None:
                if not isinstance(definition_id, str):
                    raise ValueError("Expected a builtin/<id> or user/<id> definition.")
                _definition_path(definition_id)
            launch_options = {} if definition_id is not None else {
                "include_shell_tools": _host_shell_tools_enabled_for_request(http_request, runtime.policy),
            }
            run = start_swarm_run(
                runtime, preset_name,
                user_vars,
                definition_id=definition_id,
                revision=payload.get("revision") if definition_id is not None else None,
                as_of=payload.get("as_of") if definition_id is not None else None,
                language=payload.get("language"),
                **launch_options,
            )
            return {"id": run.id, "status": run.status.value, "preset_name": run.preset_name}
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except DeskRevisionConflict as e:
            raise HTTPException(status_code=409, detail=str(e))
        except InvalidDeskDefinition:
            raise HTTPException(status_code=422, detail=INVALID_DEFINITION_DETAIL) from None
        except DeskLaunchConfigurationError as e:
            raise HTTPException(
                status_code=422, detail={"code": "desk_launch_configuration_invalid", "message": str(e)},
            ) from None
        except DeskModelConfigurationError as e:
            raise HTTPException(
                status_code=422,
                detail={"code": e.code, "message": str(e), "settings_path": "/settings"},
            ) from None
        except DeskVariableError as e:
            raise HTTPException(
                status_code=422, detail={"code": e.code, "message": str(e), "fields": e.fields},
            ) from None
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.get("/swarm/runs", dependencies=[Depends(require_auth)])
    async def list_swarm_runs(limit: int = Query(20, ge=1, le=100)):
        """List swarm runs newest first with projected status."""
        from src.desk.entry import desk_card_fields

        runtime = _get_swarm_runtime()
        runs = runtime._store.list_runs(limit=limit)
        items = []
        for r in runs:
            reconciled = runtime._store.reconcile_run(r, write=False)
            items.append(
                {
                    "id": reconciled.id,
                    "preset_name": reconciled.preset_name,
                    "status": reconciled.status.value,
                    "is_stale": runtime._store.is_run_stale(reconciled),
                    "created_at": reconciled.created_at,
                    "completed_at": reconciled.completed_at,
                    "task_count": len(reconciled.tasks),
                    **desk_card_fields(runtime._store, reconciled),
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
        runtime = _get_swarm_runtime()
        loaded = runtime._store.load_run(run_id)
        if not loaded:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

        run = runtime._store.reconcile_run(loaded, write=False)

        from src.api.desk_routes import _read_run_definition_snapshot, _run_definition_metadata, _run_step_labels
        from src.desk.entry import desk_card_fields
        from src.swarm.models import public_model_metadata, public_provider_metadata
        from src.swarm.serialization import serialize_task
        from src.tools.desk_runs_tool import desk_run_payload, read_lead_view

        desk_fields: dict[str, Any] = {**desk_card_fields(runtime._store, run)}
        lead = read_lead_view(run_id) if run.kind == "desk" else None
        if lead is not None:
            desk_fields.update(
                kind="desk", definition_id=run.preset_name, display_name=lead.title,
                lead={**desk_run_payload(lead, runtime._store), "report_markdown": lead.report_markdown},
            )
        elif run.kind == "desk":
            definition_snapshot = _read_run_definition_snapshot(runtime._store, run_id)
            desk_fields.update(_run_definition_metadata(definition_snapshot))
            desk_fields["desk_steps"] = _run_step_labels(definition_snapshot, run)
        return {
            "id": run.id,
            "preset_name": run.preset_name,
            "status": run.status.value,
            "is_stale": runtime._store.is_run_stale(run),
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
        import asyncio

        _host_validate_path_param(run_id, "run_id")
        runtime = _get_swarm_runtime()
        if not runtime._store.load_run(run_id):
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

        async def event_stream():
            # Browser EventSource reconnects with Last-Event-ID. Keep the
            # existing query parameter for non-browser and older clients.
            idx = last_event_id if last_event_id is not None else last_index
            while True:
                if await request.is_disconnected():
                    break
                run = runtime._store.load_run(run_id)
                if not run:
                    yield 'event: done\ndata: {"status": "missing"}\n\n'
                    break
                reconciled, recovery = runtime._store.project_run(run)
                if recovery is not None:
                    journal = runtime._store.read_events(run_id)
                    if all(evt.type != recovery.type for evt in journal):
                        journal.append(recovery)
                    events = journal[idx:]
                else:
                    events = runtime._store.read_events(run_id, after_index=idx)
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
        from src.swarm.store import _RunStateLockError

        runtime = _get_swarm_runtime()
        try:
            cancelled = cancel_run(runtime, runtime._store, run_id, raise_lock_errors=True)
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

    @app.post("/swarm/runs/{run_id}/retry", dependencies=[Depends(require_auth)])
    async def retry_swarm_run(run_id: str, http_request: Request, resume: bool = Query(False)):
        """Retry a failed, stale, or cancelled swarm run.

        Creates a new run with the same preset and user_vars as the original.
        ``resume=true`` replays: completed upstream tasks and their artifacts
        are carried into the new run. Compatible unfinished tasks continue
        from saved context; tasks without checkpoints restart from those reports.
        """
        _host_validate_path_param(run_id, "run_id")
        runtime = _get_swarm_runtime()
        loaded = runtime._store.load_run(run_id)
        if not loaded:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

        # Reconcile first so a stale "running" run whose host died gets demoted
        # before we gate on status; only a genuinely active run blocks retry.
        from src.swarm.models import RunStatus

        reconciled = runtime._store.reconcile_run(loaded, write=False)
        if reconciled.status == RunStatus.running:
            raise HTTPException(
                status_code=409, detail="Cannot retry a running run. Cancel it first."
            )
        if getattr(reconciled, "kind", None) == "desk":
            from src.desk.entry import DESK_RETRY_ERROR

            raise HTTPException(status_code=409, detail=DESK_RETRY_ERROR)
        if resume and reconciled.status not in (RunStatus.failed, RunStatus.cancelled):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot resume a run in status '{reconciled.status.value}'; "
                    "resume only applies to failed or cancelled runs."
                ),
            )

        try:
            new_run = runtime.start_run(
                reconciled.preset_name,
                reconciled.user_vars or {},
                include_shell_tools=_host_shell_tools_enabled_for_request(http_request, runtime.policy),
                resume_from=reconciled if resume else None,
                retry_source_id=run_id,
            )
            return {
                "id": new_run.id,
                "status": new_run.status.value,
                "preset_name": new_run.preset_name,
            }
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
