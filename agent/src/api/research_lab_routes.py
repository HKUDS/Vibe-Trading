"""Authenticated, bounded research jobs with durable reports and polling."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from src.api.state import _research_tasks as _TASKS
from src.research_lab import service
from src.research_lab.exports import build_walk_forward_folds_csv

_MAX_WORKERS = 2


class StudySubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    request: dict[str, Any]


def register_research_lab_routes(app: FastAPI, require_auth, require_write_auth) -> None:
    """Mount a single catalog/job API backed by the CLI's shared service."""

    @app.get("/api/research-lab/catalog", dependencies=[Depends(require_auth)])
    async def catalog():
        return await asyncio.to_thread(service.catalog)

    @app.post("/api/research-lab/jobs", dependencies=[Depends(require_write_auth)], status_code=202)
    async def submit(payload: StudySubmission):
        if len(_TASKS) >= _MAX_WORKERS:
            raise HTTPException(429, "Two research jobs are already running; retry after one finishes")
        # Reserve a worker before reading potentially large replay evidence.
        # Keep the task alive through execution even if the HTTP client leaves.
        accepted = asyncio.get_running_loop().create_future()

        async def run():
            try:
                state = await asyncio.to_thread(service.create_job, payload.action, payload.request)
            except Exception as exc:
                if not accepted.done():
                    accepted.set_exception(exc)
                return
            if not accepted.done():
                accepted.set_result(state)
            await asyncio.to_thread(service.execute_job, state["id"])

        task = asyncio.create_task(run())
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
        try:
            return await accepted
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/research-lab/jobs/{job_id}", dependencies=[Depends(require_auth)])
    async def get_job(job_id: str):
        try:
            return await asyncio.to_thread(service.review_job, job_id)
        except (ValueError, OSError) as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/research-lab/jobs/{job_id}/report", dependencies=[Depends(require_auth)])
    async def report(job_id: str, format: Literal["json", "oos_equity_csv", "folds_csv", "consolidated_csv"] = "json",
                     report_sha256: str | None = None, scenario: int = 1):
        try:
            if format == "consolidated_csv":
                if not report_sha256 or scenario < 1:
                    raise HTTPException(422, "Supply report_sha256 and a scenario starting at 1.")
                content = await asyncio.to_thread(service.consolidated_csv, job_id, report_sha256, scenario)
                filename = f"research-{job_id}-accounts-{scenario}.csv"
                return Response(content, media_type="text/csv",
                                headers={"Content-Disposition": f'attachment; filename="{filename}"'})
            if format != "json":
                state = await asyncio.to_thread(service.review_job, job_id, report_sha256)
            else:
                state = await asyncio.to_thread(service.get_job, job_id)
        except (ValueError, OSError) as exc:
            raise HTTPException(409 if report_sha256 is not None else 404, str(exc)) from exc
        if state["status"] != "completed":
            raise HTTPException(409, "research report is not complete")
        if format == "json":
            if report_sha256 is None:
                return state["result"]
            # A historical report remains readable even if trial files have
            # since changed. Return its exact bytes, never a re-serialization.
            path = service.job_root(job_id) / "report.json"
            if state.get("report_sha256") != report_sha256 or path.is_symlink() or not path.is_file():
                raise HTTPException(409, "Report changed. Reopen the study before downloading.")
            try:
                content = await asyncio.to_thread(path.read_bytes)
            except OSError as exc:
                raise HTTPException(409, "Report unavailable. Reopen the study.") from exc
            if sha256(content).hexdigest() != report_sha256:
                raise HTTPException(409, "Report changed. Reopen the study before downloading.")
            return Response(content, media_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="research-{job_id}.json"'})
        # Legacy inline fold tables have no separate report to verify. Keep
        # their unpinned CSV formatter and its own value/plan validation.
        if state["action"] == "walk_forward" and (
            state.get("source_check", {}).get("status") == "unavailable"
            or (state.get("report_sha256") and state["evidence_check"]["status"] == "unavailable")
        ):
            raise HTTPException(409, "Study or source files changed. Restore the originals or rerun the study.")
        if format == "folds_csv":
            if state["action"] != "walk_forward":
                raise HTTPException(422, "Fold export is only available for walk-forward jobs")
            try:
                content = build_walk_forward_folds_csv(state["result"])
            except (KeyError, TypeError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
            return Response(
                content,
                media_type="text/csv",
                headers={"Content-Disposition": f'attachment; filename="research-{job_id}-folds.csv"'},
            )
        if state["action"] != "walk_forward":
            raise HTTPException(422, "OOS equity export is only available for walk-forward jobs")
        artifact = service.job_root(job_id) / "oos_equity.csv"
        if artifact.is_symlink() or not artifact.is_file():
            raise HTTPException(409, "OOS equity artifact is unavailable; rerun the walk-forward job")
        # Serve exactly the bytes checked, even if the file changes later.
        try:
            content = await asyncio.to_thread(artifact.read_bytes)
        except OSError as exc:
            raise HTTPException(409, "OOS equity unavailable. Rerun the walk-forward job.") from exc
        if sha256(content).hexdigest() != state["result"].get("oos_equity_sha256"):
            raise HTTPException(409, "OOS equity changed or lacks a digest. Rerun the walk-forward job.")
        return Response(
            content,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="research-{job_id}-oos-equity.csv"'},
        )
