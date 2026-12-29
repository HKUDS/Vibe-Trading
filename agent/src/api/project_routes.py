"""HTTP routes for research projects (#2518, step 6).

Every route goes through the two agent tools, so validation, evidence gates,
secret refusal and size limits are the same code the model runs: reads through
``project``, writes through ``project_write`` with ``source="user"``. A user
write therefore makes a user-owned entry, which the model may read but not
overwrite, and is not limited to runs one session produced.

Reads need the API auth; writes need the settings-write auth, which also
rejects cross-site browser requests. Attaching a session lives with the
session routes (``PUT /sessions/{id}/project``).
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, Literal, Optional

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

#: Fields a write body may not set: the route decides them.
_ROUTE_FIELDS = frozenset({"action", "target", "id"})
#: Largest JSON body a write accepts, in characters.
_MAX_BODY_CHARS = 1_000_000
_RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,200}")


class ProjectCreate(BaseModel):
    """A new project."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=200)
    question: str = Field("", max_length=5000)


class ProjectUpdate(BaseModel):
    """Changes to a project."""

    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    question: Optional[str] = Field(None, max_length=5000)
    status: Optional[Literal["active", "archived"]] = None


class LifecycleChange(BaseModel):
    """Enable or disable an idea."""

    model_config = ConfigDict(extra="forbid")
    reason: Optional[str] = Field(None, max_length=2000)


def _read_tool() -> Any:
    from src.tools.project_tool import ProjectTool

    return ProjectTool()


def _write_tool() -> Any:
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.tools.project_tool import ProjectWriteTool

    return ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), source="user")


def _reply(raw: str) -> dict[str, Any]:
    """Turn a tool envelope into a response, or the matching HTTP error.

    Args:
        raw: The tool's JSON reply.

    Returns:
        The reply without its ``status`` field.

    Raises:
        HTTPException: 404 for a missing entry, 409 for a refused write
            (a secret, a limit, a user-owned entry), 422 for invalid input.
    """
    payload = json.loads(raw)
    status = payload.pop("status", "ok")
    if status in ("ok", "success"):
        return payload
    message = str(payload.get("error") or payload.get("reason") or status)
    if status == "refused":
        raise HTTPException(409, message)
    if "not found" in message:
        raise HTTPException(404, message)
    raise HTTPException(422, message)


def _fields(body: dict[str, Any]) -> dict[str, Any]:
    """Check a write body against the write tool's parameters.

    Args:
        body: Request JSON.

    Returns:
        The fields to pass on.

    Raises:
        HTTPException: 422 for an unknown or route-owned field, or an oversized body.
    """
    from src.tools.project_tool import ProjectWriteTool

    if len(json.dumps(body, ensure_ascii=False, default=str)) > _MAX_BODY_CHARS:
        raise HTTPException(422, f"request body must serialize to at most {_MAX_BODY_CHARS} characters")
    allowed = set(ProjectWriteTool.parameters["properties"]) - _ROUTE_FIELDS
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise HTTPException(422, f"unknown fields: {', '.join(unknown)}")
    return {key: value for key, value in body.items() if value is not None}


def _linked_projects(run_path: Any) -> list[dict[str, Any]]:
    from src.projects.shared import get_store

    store = get_store()
    projects = []
    for project_id in store.projects_for_run(run_path):
        record = store.get_project(project_id)
        if record is not None:
            projects.append({"project_id": record.project_id, "name": record.name, "status": record.status})
    return projects


def _linked_run_figures(dst: Any) -> dict[str, Any] | None:
    """Read only the linked run's own card, never link-time estimates."""
    from src.projects.runrefs import RunRef, resolve, to_ref
    from src.ui_services import load_json_file

    try:
        ref = RunRef.from_dict(dst)
        root = resolve(ref).resolve()
        path = root / "run_card.json"
        if ref.unrooted or to_ref(root).unrooted or path.is_symlink() or not path.is_file():
            return None
        card = load_json_file(path)
    except (OSError, RuntimeError, KeyError, ValueError, TypeError):
        return None
    metrics = card.get("metrics") if isinstance(card, dict) else None
    if not isinstance(metrics, dict):
        return None
    figures = {key: value for key in ("total_return", "annual_return", "sharpe", "max_drawdown")
               if type(value := metrics.get(key)) in (int, float) and abs(value) <= sys.float_info.max}
    if not figures:
        return None
    backtest = card.get("backtest")
    codes = backtest.get("codes") if isinstance(backtest, dict) else None
    if isinstance(codes, list):
        figures["codes"] = [code for code in codes if isinstance(code, str)][:3]
    return {"run_id": root.name, **figures}


def project_summaries(status: str = "active") -> list[dict[str, Any]]:
    """Projects with their idea, note and run counts, newest first.

    Args:
        status: ``active``, ``archived`` or ``all``.

    Returns:
        One row per project.
    """
    from src.projects.shared import get_store

    store = get_store()
    rows = []
    for record in store.list_projects():
        if status != "all" and record.status != status:
            continue
        edges = store.edges(record.project_id, kind="run", include_stale=False)
        runs = {json.dumps(e.dst, sort_keys=True) for e in edges}
        latest = _linked_run_figures(edges[-1].dst) if edges else None
        rows.append({**record.to_dict(), "idea_count": len(store.list_ideas(project_id=record.project_id)),
                     "note_count": len(store.list_notes(record.project_id)), "run_count": len(runs),
                     **({"latest_run": latest} if latest else {})})
    return rows


def register_project_routes(app: FastAPI, require_auth: Any, require_write_auth: Any) -> None:
    """Mount the project routes.

    Args:
        app: The FastAPI app.
        require_auth: Read dependency.
        require_write_auth: Write dependency (settings-write auth with cross-site rejection).
    """
    read = [Depends(require_auth)]
    write = [Depends(require_write_auth)]

    @app.get("/api/projects", dependencies=read)
    def list_projects(status: Literal["active", "archived", "all"] = "active") -> dict[str, Any]:
        return {"projects": project_summaries(status)}

    @app.get("/api/projects/search", dependencies=read)
    def search(
        target: Literal["projects", "ideas", "notes"] = "ideas",
        query: Optional[str] = Query(None, max_length=500),
        project_id: Optional[str] = None,
        kind: Optional[Literal["hypothesis", "strategy", "factor"]] = None,
        stage: Optional[str] = None,
        lifecycle: Optional[str] = None,
        scope: Optional[Literal["all", "ideas", "zoo"]] = None,
        gated: Optional[bool] = None,
        regime: Optional[Literal["bear_market", "bull_market", "structural"]] = None,
        min_sharpe: Optional[float] = None,
        min_evidence_quality: Optional[Literal["adequate", "marginal", "insufficient", "any"]] = None,
        min_trades: Optional[int] = None,
        cost_feasible: Optional[bool] = None,
        include_stale: Optional[bool] = None,
        universe: Optional[str] = None,
        subject: Optional[str] = None,
        idea_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: Optional[str] = None,
        run_id: Optional[str] = None,
        limit: int = Query(20, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        args = {k: v for k, v in locals().items() if v is not None}
        return _reply(_read_tool().execute(action="search", **args))

    @app.get("/api/projects/linked", dependencies=read)
    def linked(run_id: Optional[str] = None, study_id: Optional[str] = None) -> dict[str, Any]:
        from src.config.paths import get_runs_dir

        if bool(run_id) == bool(study_id):
            raise HTTPException(422, "give run_id or study_id")
        if run_id:
            if not _RUN_ID.fullmatch(run_id) or run_id in (".", ".."):
                raise HTTPException(422, "run_id must be a run directory name")
            return {"projects": _linked_projects(get_runs_dir() / run_id)}
        from src.research_lab import service

        try:
            root = service.job_root(str(study_id))
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"projects": _linked_projects(root)}

    @app.get("/api/projects/ideas/{idea_id}/research", dependencies=read)
    def research(idea_id: str, query: str = "", offset: int = Query(0, ge=0),
                 limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
        paging = dict(offset=offset, limit=limit) if query.startswith("rows:") else {}
        return _reply(_read_tool().execute(action="research", id=idea_id, query=query, **paging))

    @app.post("/api/projects/ideas/{idea_id}/research", dependencies=write)
    def file_research(idea_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        return _reply(_write_tool().execute(action="research", id=idea_id, config=payload))

    @app.get("/api/projects/ideas/{idea_id}", dependencies=read)
    def get_idea(idea_id: str) -> dict[str, Any]:
        return _reply(_read_tool().execute(action="get", id=idea_id))

    @app.get("/api/projects/ideas/{idea_id}/decay-check", dependencies=read)
    def decay_check(idea_id: str) -> dict[str, Any]:
        return _reply(_read_tool().execute(action="decay_check", id=idea_id))

    @app.get("/api/projects/notes/{note_id}", dependencies=read)
    def get_note(note_id: str) -> dict[str, Any]:
        return _reply(_read_tool().execute(action="get", id=note_id))

    @app.get("/api/projects/notes/{note_id}/compare", dependencies=read)
    def compare(note_id: str, from_revision: Optional[int] = None, to_revision: Optional[int] = None,
                from_identity: Optional[str] = None, to_identity: Optional[str] = None,
                format: Optional[Literal["json", "markdown"]] = None) -> dict[str, Any]:
        args = {k: v for k, v in {"from_revision": from_revision, "to_revision": to_revision,
                                  "from_identity": from_identity, "to_identity": to_identity,
                                  "format": format}.items() if v is not None}
        return _reply(_read_tool().execute(action="compare", id=note_id, **args))

    @app.get("/api/projects/notes/{note_id}/export", dependencies=read)
    def export(note_id: str, format: Literal["json", "markdown"] = "markdown",
               from_revision: Optional[int] = None, to_revision: Optional[int] = None) -> dict[str, Any]:
        args = {k: v for k, v in {"from_revision": from_revision, "to_revision": to_revision}.items()
                if v is not None}
        return _reply(_read_tool().execute(action="export", id=note_id, format=format, **args))

    @app.get("/api/projects/{project_id}", dependencies=read)
    def get_project(project_id: str) -> dict[str, Any]:
        return _reply(_read_tool().execute(action="get", id=project_id))

    # -- writes -------------------------------------------------------------------

    @app.post("/api/projects", dependencies=write, status_code=201)
    def create_project(payload: ProjectCreate) -> dict[str, Any]:
        return _reply(_write_tool().execute(action="save", target="project", **payload.model_dump()))

    @app.patch("/api/projects/{project_id}", dependencies=write)
    def update_project(project_id: str, payload: ProjectUpdate) -> dict[str, Any]:
        from src.projects import ProjectRefused
        from src.projects.shared import get_store

        changes = payload.model_dump(exclude_none=True)
        if not changes:
            raise HTTPException(422, "nothing to change")
        try:
            project = get_store().update_project(project_id, source="user", **changes)
        except ProjectRefused as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0]) if exc.args else str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"project": project.to_dict()}

    @app.post("/api/projects/{project_id}/ideas", dependencies=write, status_code=201)
    def create_idea(project_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        fields = {**_fields(payload), "project_id": project_id}
        return _reply(_write_tool().execute(action="save", target="idea", **fields))

    @app.patch("/api/projects/ideas/{idea_id}", dependencies=write)
    def update_idea(idea_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        fields = _fields(payload)
        fields.pop("project_id", None)
        return _reply(_write_tool().execute(action="save", target="idea", id=idea_id, **fields))

    @app.post("/api/projects/{project_id}/notes", dependencies=write, status_code=201)
    def create_note(project_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        fields = {**_fields(payload), "project_id": project_id}
        return _reply(_write_tool().execute(action="save", target="note", **fields))

    @app.post("/api/projects/notes/{note_id}/revisions", dependencies=write, status_code=201)
    def revise_note(note_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        fields = _fields(payload)
        fields.pop("project_id", None)
        return _reply(_write_tool().execute(action="save", target="note", id=note_id, **fields))

    @app.post("/api/projects/links", dependencies=write)
    def link(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Link runs, a memory thesis or a goal to a project, idea or note (body ``id`` names it)."""
        item_id = payload.get("id")
        if not isinstance(item_id, str) or not item_id:
            raise HTTPException(422, "id names the project, idea or note to link to")
        fields = _fields({k: v for k, v in payload.items() if k != "id"})
        return _reply(_write_tool().execute(action="link", id=item_id, **fields))

    @app.post("/api/projects/ideas/{idea_id}/enable", dependencies=write)
    def enable(idea_id: str, payload: LifecycleChange) -> dict[str, Any]:
        return _reply(_write_tool().execute(action="enable", id=idea_id, reason=payload.reason))

    @app.post("/api/projects/ideas/{idea_id}/disable", dependencies=write)
    def disable(idea_id: str, payload: LifecycleChange) -> dict[str, Any]:
        return _reply(_write_tool().execute(action="disable", id=idea_id, reason=payload.reason))

    @app.post("/api/projects/ideas/{idea_id}/adapt", dependencies=write)
    def adapt(idea_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        fields = _fields(payload)
        return _reply(_write_tool().execute(action="adapt", id=idea_id, **fields))

    @app.post("/api/projects/evidence/refresh", dependencies=write)
    def refresh_evidence(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Rebuild regime evidence from runs; body ``id`` names an idea whose linked runs are used."""
        item_id = payload.get("id")
        fields = _fields({k: v for k, v in payload.items() if k != "id"})
        if item_id is not None:
            fields["id"] = str(item_id)
        return _reply(_write_tool().execute(action="refresh_evidence", **fields))

    @app.post("/api/projects/scan", dependencies=write)
    def scan(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        return _reply(_write_tool().execute(action="scan", **_fields(payload)))
