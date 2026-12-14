"""Confine explicitly configured role file output to its own workspace."""

from __future__ import annotations

import json
from pathlib import Path

from src.tools.path_utils import FileRoots
from src.tools.write_file_tool import WriteFileTool


class ScopedWriteFileTool(WriteFileTool):
    """Write authored deliverables without exposing runtime state or other roots.

    Args:
        roots: File roots with confined_writes set to this role's workspace.
    """

    def __init__(self, *, roots: FileRoots) -> None:
        if roots.confined_writes is None:
            raise ValueError("Desk writer requires a confined workspace")
        super().__init__(roots=roots, publish_reports=False)

    def execute(self, **kwargs) -> str:
        """Create a local deliverable using the existing file-root checks.

        Args:
            **kwargs: Path, content and the assigned run directory.

        Returns:
            File outcome or a correctable containment error.
        """
        from .handoffs import _relative

        try:
            path = kwargs.get("path") or kwargs.get("file_path") or kwargs.get("filepath")
            if not isinstance(path, str):
                raise ValueError("Provide a workspace-relative path")
            root = self.roots.confined_writes.resolve()
            candidate = Path(path)
            if candidate.is_absolute():
                path = str(candidate.relative_to(root))
            _relative(path)
            kwargs = {**kwargs, "path": path}
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)})
        return super().execute(**kwargs)
