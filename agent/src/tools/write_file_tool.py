"""Write file tool: create or overwrite files in the workspace."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from src.tools.tool_errors import status_error
from src.agent.tools import BaseTool, FileBoundTool
from src.tools.path_utils import FileRoots, _resolve_write_path
from src.tools.redaction import redact_internal_paths


class WriteFileTool(FileBoundTool, BaseTool):
    """Create or overwrite a workspace file, creating parent directories as needed."""

    name = "write_file"
    _workspace_description = (
        "Write content to a file in the workspace or configured write roots. "
        "A .pdf path renders Markdown/text to a real PDF; other paths write UTF-8 text. "
        "Creates parent directories automatically. Use the returned success/error as the authoritative outcome."
    )
    description = _workspace_description + (
        " Include the returned download URL for PDF reports. Save user-facing .md and .csv "
        "under the current run for Web downloads. Cite filenames, never local absolute paths or credentials in the content."
    )
    catalog_summary = (
        "Write a text file in the workspace, or a PDF when the path ends in .pdf; edit_file "
        "changes part of an existing file."
    )
    is_readonly = False
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path relative to run_dir"},
            "content": {"type": "string", "description": "Content to write"},
        },
        "required": ["path", "content"],
    }
    repeatable = True

    def __init__(self, *, roots: FileRoots, publish_reports: bool = True) -> None:
        """Bind write roots and decide whether to stage downloadable PDFs.

        Args:
            roots: File roots authorized by the host.
            publish_reports: Whether successful PDF writes stage a global download.
        """
        super().__init__(roots=roots)
        self._publish_reports = publish_reports
        if not publish_reports:
            self.description = self._workspace_description

    def execute(self, **kwargs: Any) -> str:
        """Write content to a file.

        Args:
            **kwargs: Must include path and content. Optional run_dir.

        Returns:
            JSON string with bytes_written or an error.
        """
        # DeepSeek-v4-pro (and some other models) sometimes emit write_file
        # with the path under an aliased key, or omit it entirely. Accept the
        # common aliases and return a correctable error instead of raising a
        # hard KeyError the model can't recover from.
        file_path = (
            kwargs.get("path")
            or kwargs.get("file_path")
            or kwargs.get("filepath")
            or kwargs.get("filename")
            or kwargs.get("file")
        )
        if not file_path:
            return status_error("missing required argument 'path' (string): the file path relative to run_dir")
        content = next(
            (kwargs[key] for key in ("content", "text", "data") if kwargs.get(key) is not None),
            None,
        )
        if content is None:
            return status_error("missing required argument 'content' (string): the file content to write")
        run_dir = kwargs.get("run_dir")

        try:
            resolved = _resolve_write_path(file_path, run_dir, self.roots)
        except ValueError as exc:
            return status_error(str(exc))

        try:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            artifact = {}
            if resolved.suffix.lower() == ".pdf":
                from src.tools.pdf_report import render_markdown_pdf
                render_markdown_pdf(content, resolved)
                artifact = {"media_type": "application/pdf"}
                if self._publish_reports:
                    from src.tools.report_artifacts import publish_pdf
                    try:
                        artifact = publish_pdf(resolved)
                        with resolved.open("rb") as generated:
                            artifact["output_sha256"] = hashlib.file_digest(generated, "sha256").hexdigest()
                    except OSError as exc:
                        # The requested file exists even if staging fails.
                        artifact["download_error"] = redact_internal_paths(str(exc))
            else:
                resolved.write_text(content, encoding="utf-8")
                if self._publish_reports and resolved.suffix.lower() in {".md", ".csv"}:
                    artifact["output_sha256"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
            return json.dumps(
                {
                    "status": "ok",
                    "path": str(resolved),
                    "bytes_written": resolved.stat().st_size,
                    "requested_path": str(file_path),
                    **artifact,
                },
                ensure_ascii=False,
            )
        except Exception as exc:
            return status_error(redact_internal_paths(str(exc)))
