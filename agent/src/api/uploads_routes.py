"""Upload and Shadow Account report HTTP routes.

Mounted by ``agent/api_server.py`` via ``register_uploads_routes(app, ...)``.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse

from src.api._compat import _api_host, host_attr
from src.config.paths import get_runtime_root, get_uploads_dir

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

UPLOADS_DIR = get_uploads_dir()
MAX_UPLOAD_SIZE = 50 * 1024 * 1024  # 50 MB
_UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB

_ALLOWED_UPLOAD_EXT = frozenset(
    {
        # documents
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".rtf",
        ".odt",
        ".ods",
        ".odp",
        # data and plain text (excludes active/config formats like .html, .svg, .js, .env, .yaml)
        ".csv",
        ".tsv",
        ".txt",
        ".md",
        ".markdown",
        ".log",
        ".json",
        ".jsonl",
        ".toml",
        ".rst",
        # raster images (excludes .svg)
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
    }
)

_BLOCKED_UPLOAD_NAMES = {
    "dockerfile",
    "containerfile",
}

_SHADOW_ID_RE = re.compile(r"^shadow_[0-9a-f]{8}$")

# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

AuthDep = Callable[..., Awaitable[Any] | Any]


def register_uploads_routes(
    app: FastAPI,
    require_auth: AuthDep | None = None,
) -> None:
    """Mount the upload routes onto ``app``.

    Args:
        app: The host FastAPI app.
        require_auth: Header-auth dependency for JSON endpoints.

    For backwards compatibility, when the dependency callable is not passed
    explicitly we resolve it from the host ``api_server`` module via
    ``sys.modules``. Prefer the explicit form in new call sites.
    """
    if require_auth is None:
        host = _api_host()
        if host is None:  # pragma: no cover - only triggers on unusual import setups
            raise RuntimeError(
                "register_uploads_routes: api_server module not in sys.modules; "
                "pass require_auth explicitly"
            )
        require_auth = host.require_auth

    @app.get("/api/reports/{report_id}", dependencies=[Depends(require_auth)])
    async def get_generated_report(report_id: str):
        """Download only a staged generated PDF via an opaque ID."""
        from src.tools.report_artifacts import report_path

        path = report_path(report_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Report not found")
        return FileResponse(path, media_type="application/pdf", filename=path.name)

    @app.get("/shadow-reports/{shadow_id}", dependencies=[Depends(require_auth)])
    async def get_shadow_report(shadow_id: str, format: str = "html"):
        """Serve a rendered Shadow Account report.

        Reports live under ``<runtime-root>/shadow_reports/<shadow_id>.{html,pdf}``
        (``~/.vibe-trading`` unless ``VIBE_TRADING_HOME`` overrides it).
        """
        if not _SHADOW_ID_RE.match(shadow_id):
            raise HTTPException(status_code=400, detail="invalid shadow_id")
        if format not in ("html", "pdf"):
            raise HTTPException(status_code=400, detail="format must be html or pdf")

        # Same root the report writer uses, so VIBE_TRADING_HOME is honoured.
        reports_dir = get_runtime_root() / "shadow_reports"
        path = reports_dir / f"{shadow_id}.{format}"
        if not path.exists():
            raise HTTPException(
                status_code=404, detail=f"Shadow report not found: {shadow_id}.{format}"
            )

        media_type = (
            "text/html; charset=utf-8" if format == "html" else "application/pdf"
        )
        return FileResponse(
            path,
            media_type=media_type,
            headers={"Content-Disposition": f'inline; filename="{shadow_id}.{format}"'},
        )

    @app.post("/upload", dependencies=[Depends(require_auth)])
    async def upload_file(file: UploadFile):
        """Upload any document or data file (max 50MB).

        Accepts most common formats: PDF, Word, Excel, PowerPoint, images,
        CSV/TSV, plain text, JSON, and TOML. Executables, executable-adjacent
        source/config/template files, and archives are rejected.
        """
        if not file.filename:
            raise HTTPException(status_code=400, detail="Missing filename")
        # Strip Windows trailing dots/spaces before extracting the extension so
        # names like "payload.exe." or "evil.html " cannot bypass validation.
        filename = Path(file.filename).name.rstrip(" .")
        if not filename:
            raise HTTPException(status_code=400, detail="Missing filename")
        ext = Path(filename).suffix.lower()
        if (
            not ext
            or ext not in _ALLOWED_UPLOAD_EXT
            or filename.lower() in _BLOCKED_UPLOAD_NAMES
        ):
            raise HTTPException(
                status_code=400,
                detail="This file type is not allowed for upload.",
            )

        uploads_dir = host_attr("UPLOADS_DIR", UPLOADS_DIR)
        max_size = host_attr("MAX_UPLOAD_SIZE", MAX_UPLOAD_SIZE)
        chunk_size = host_attr("_UPLOAD_CHUNK_SIZE", _UPLOAD_CHUNK_SIZE)

        safe_name = f"{uuid.uuid4().hex}{ext}"
        dest = uploads_dir / safe_name
        total_size = 0

        try:
            uploads_dir.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as handle:
                while True:
                    chunk = await file.read(chunk_size)
                    if not chunk:
                        break
                    total_size += len(chunk)
                    if total_size > max_size:
                        handle.close()
                        if dest.exists():
                            dest.unlink()
                        raise HTTPException(
                            status_code=413,
                            detail=f"File too large (limit {max_size // (1024 * 1024)} MB)",
                        )
                    handle.write(chunk)
        except asyncio.CancelledError:
            # The destination is not published until the route returns. A
            # cancelled read must not leave that partial upload orphaned.
            dest.unlink(missing_ok=True)
            raise
        except HTTPException:
            raise
        except OSError as exc:
            if dest.exists():
                dest.unlink()
            raise HTTPException(
                status_code=500,
                detail="Upload failed while storing the file. Please retry or choose a different file.",
            ) from exc
        finally:
            await file.close()

        return {
            "status": "ok",
            "file_path": f"uploads/{safe_name}",
            "filename": filename,
        }
