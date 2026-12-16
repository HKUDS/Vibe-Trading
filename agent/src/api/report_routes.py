"""Read-only catalog beside the existing generated PDF download route."""

from typing import Literal
from urllib.parse import quote

from fastapi import Depends, HTTPException, Query, Response

from src.reports import backtest, catalog


def result_path(root, run_id, variant, version, report_sha256=None):
    """Resolve a run and verify its content before and after a pinned read.

    Args:
        root: Trusted runs directory.
        run_id: Run identifier.
        variant: Direct child report.
        version: Content digest or None for a legacy read.
        report_sha256: Optional digest of the selected project report card.

    Returns:
        Validated run directory.

    Raises:
        HTTPException: Unknown run or changed evidence.
    """
    try:
        if variant and not version:
            raise ValueError("Variant requires a pinned report")
        directory = backtest.directory(root, run_id, variant)
        if (version is not None or report_sha256 is not None) and run_id.startswith("personal-"):
            raise ValueError("Not a published report")
        if version is not None and backtest.version(directory, variant=variant)[0] != version:
            raise ValueError("Changed result")
        if report_sha256 is not None:
            from src.reports.integrity import verify_report

            verify_report(directory, report_sha256)
        elif version is None:
            try:
                backtest.verify_manifest(directory)
            except (ValueError, OSError) as exc:
                raise HTTPException(409, "Report changed. Restore its original files or rerun the backtest.") from exc
        return directory
    except (OSError, ValueError) as exc:
        if version is None and report_sha256 is None and not variant:
            raise HTTPException(404, f"Run {run_id} not found") from exc
        raise HTTPException(409, "Report unavailable or changed. Refresh the report list.") from exc


def register(app, require_auth, runs_root):
    """Register authenticated report reads.

    Args:
        app: API host.
        require_auth: Shared authentication dependency.
        runs_root: Callable resolving the host run directory.
    """
    read = [Depends(require_auth)]

    @app.get("/api/reports", dependencies=read)
    def reports(
        response: Response,
        source: Literal["", "backtest", "desk", "agent", "portfolio"] = "",
        limit: int = Query(30, ge=1, le=100),
        offset: int = Query(0, ge=0),
        search: str = Query("", max_length=300),
        status: str = "",
        order: Literal["created_desc", "created_asc", "return_desc", "sharpe_desc"] = "created_desc",
        since: float | None = None,
        until: float | None = None,
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return catalog.catalog(
            root=runs_root(),
            source=source,
            limit=limit,
            offset=offset,
            search=search,
            status=status,
            order=order,
            since=since,
            until=until,
        )

    @app.get("/api/reports/{source}/{key}/export", dependencies=read)
    def download(source: str, key: str, version: str, part: str, variant: str = ""):
        try:
            data, mime, filename = catalog.export(source, key, version, part, variant=variant, root=runs_root())
        except catalog.Changed as exc:
            raise HTTPException(409, "Report changed. Refresh the catalog and select the new version.") from exc
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(404, "Report unavailable. Check the source and refresh the catalog.") from exc
        disposition = (
            f'attachment; filename="{filename}"' if filename.isascii()
            else f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
        )
        return Response(
            data,
            media_type=mime,
            headers={"Content-Disposition": disposition, "Cache-Control": "private, no-store"},
        )
