"""Expose existing receipt-producing Desk computations to eligible role cards."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.agent.tools import BaseTool, ToolRegistry

from .compute import _execute
from .evidence_capture import EvidenceCapture, _CaptureTool, _error, _MARKER
from .nodes import COMPUTE_TOOL_NAME


class ComputeTool(_CaptureTool):
    """Constrain a Desk computation or input write to the current agent.

    Args:
        tool: Underlying named tool used for its schema and policy settings.
        work: Agent directory under the root's nodes directory.
        owner: Unique ID of the current agent.
        capture: Run evidence controller.
        registry: Authorized registry used by Desk compute.
        stopped: Local or run cancellation predicate.
        tools_blocked: Budget predicate to check before starting a computation.
    """

    def __init__(
        self, tool: BaseTool, work: Path, *, owner: str, capture: EvidenceCapture,
        registry: ToolRegistry, stopped: Callable[[], bool], tools_blocked: Callable[[], bool],
    ) -> None:
        super().__init__(
            tool, work, owner=owner, capture=capture, frozen=None, observation=False,
            stopped=stopped, tools_blocked=tools_blocked,
        )
        self.registry = registry
        # One tool can write or mutate receipt-bearing workspace state. Do not
        # let the runtime batch it with other computation calls.
        self.is_readonly = False

    def to_openai_schema(self) -> dict:
        """Offer the receipt-backed interface without accepting alternate workspaces."""
        schema = deepcopy(super().to_openai_schema())
        function = schema["function"]
        params = function["parameters"]
        params["properties"].pop("run_dir", None)
        params["required"] = [key for key in params.get("required", []) if key != "run_dir"]
        params["properties"]["evidence_ids"] = {
            "type": "array", "items": {"type": "string"},
            "description": "Visible evidence IDs used by the computation.",
        }
        return schema

    def execute(self, **kwargs: Any) -> str:
        """Dispatch the protected compute path and capture its verified receipt."""
        if self.name != COMPUTE_TOOL_NAME:
            return _error("Desk role compute requires a declarative tool")
        if self._cannot_start():
            return _error("Desk agent stopped before the computation started")
        _, refusal = self.workspace_arguments(kwargs)
        if refusal:
            return _error(refusal)
        args = {key: value for key, value in kwargs.items() if key != "run_dir"}
        ledger = self._capture.ledger
        snapshot_id = ledger.get_snapshot().snapshot_id
        records = ledger.project(snapshot_id, node_id=self._owner).records
        result, computation = _execute(
            ledger.run_dir.parent, self._owner, self.registry, self.name, args,
            records, min(ledger.as_of, datetime.now(timezone.utc)),
        )
        if self._stopped():
            return _error("Desk agent stopped before the computation was delivered")
        if computation is None:
            return self._record(args, result)
        short_id = self._capture.computation(self._owner, self.name, computation, snapshot_id)
        if short_id is None:
            return _error("Desk evidence is sealed")
        data = json.loads(result)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with self._capture.lock:
            self._capture._deliver(self._owner, f"[{short_id}]\n{payload}", {short_id: {()}})
        return json.dumps({_MARKER: short_id, **data}, ensure_ascii=False, separators=(",", ":"))
