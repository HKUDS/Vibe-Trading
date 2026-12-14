"""Expose existing receipt-producing Desk computations to eligible role cards."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Any

from backtest.declarative import BacktestRequest, TOOL_NAME as DECLARATIVE_BACKTEST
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
        backtest_limits: Trusted wall-time and memory limits for backtests.
        deadline: Earlier monotonic role deadline, if configured.
    """

    def __init__(
        self, tool: BaseTool, work: Path, *, owner: str, capture: EvidenceCapture,
        registry: ToolRegistry, stopped: Callable[[], bool], tools_blocked: Callable[[], bool],
        backtest_limits: Mapping | None = None, deadline: float | None = None,
    ) -> None:
        super().__init__(
            tool, work, owner=owner, capture=capture, frozen=None, observation=False,
            stopped=stopped, tools_blocked=tools_blocked,
        )
        self.registry = registry
        self._backtest_limits = backtest_limits
        self._deadline = deadline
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
        if self.name == "backtest":
            function["description"] = (
                "Run a frozen strategy from compute/config.json and compute/code/signal_engine.py. "
                "Write those files first. Omit frozen_data_manifest and supply visible market evidence IDs."
            )
        if self.name == DECLARATIVE_BACKTEST:
            params["properties"]["evidence_ids"].update(
                minItems=1, description="Visible get_market_data evidence IDs covering the requested window.",
            )
            params["required"].append("evidence_ids")
        return schema

    def execute(self, **kwargs: Any) -> str:
        """Dispatch the protected compute path and capture its verified receipt."""
        if self.name not in {COMPUTE_TOOL_NAME, DECLARATIVE_BACKTEST, "backtest"}:
            return _error("Desk role compute requires a receipt-producing tool")
        if self._cannot_start():
            return _error("Desk agent stopped before the computation started")
        if self.name == DECLARATIVE_BACKTEST and kwargs.get("run_dir") not in (None, str(self._workspace)):
            return _error("Declarative backtests must use the assigned Desk workspace")
        if self.name == "backtest":
            if not self._backtest_limits or self._backtest_limits.get("enabled") is not True:
                return _error("Desk authored backtests require configured isolation limits")
            run_dir = kwargs.get("run_dir")
            if run_dir not in (None, ".", "compute", str(self._workspace), str(self._workspace / "compute")):
                return _error("Desk authored backtests use only the role's compute directory")
            kwargs = {key: value for key, value in kwargs.items() if key != "run_dir"}
        _, refusal = self.workspace_arguments(kwargs)
        if refusal:
            return _error(refusal)
        args = {key: value for key, value in kwargs.items() if key != "run_dir"}
        ledger = self._capture.ledger
        snapshot_id = ledger.get_snapshot().snapshot_id
        records = ledger.project(snapshot_id, node_id=self._owner).records
        limits = self._backtest_limits
        if limits and self._deadline is not None:
            remaining = self._deadline - monotonic()
            if remaining <= 0:
                return _error("Desk role deadline expired before starting the backtest")
            limits = {**limits, "timeout_seconds": min(remaining, limits["timeout_seconds"])}
        result, computation = _execute(
            ledger.run_dir.parent, self._owner, self.registry, self.name, args,
            records, min(ledger.as_of, datetime.now(timezone.utc)),
            market_inputs=self._capture.market_inputs(records) if self.name in {DECLARATIVE_BACKTEST, "backtest"} else None,
            backtest_limits=limits,
        )
        if self._stopped():
            return _error("Desk agent stopped before the computation was delivered")
        if computation is None:
            return self._record(args, result)
        source = "backtest" if self.name == DECLARATIVE_BACKTEST else self.name
        short_id = self._capture.computation(self._owner, source, computation, snapshot_id)
        if short_id is None:
            return _error("Desk evidence is sealed")
        data = json.loads(result)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with self._capture.lock:
            self._capture._deliver(self._owner, f"[{short_id}]\n{payload}", {short_id: {()}})
        return json.dumps({_MARKER: short_id, **data}, ensure_ascii=False, separators=(",", ":"))


class DeclarativeBacktestSchema(BaseTool):
    """Declare a Desk-only backtest schema for the receipt-capturing wrapper."""

    name = DECLARATIVE_BACKTEST
    description = (
        "Backtest a long-only buy-and-hold or SMA crossover strategy using visible OHLCV evidence. "
        "The isolated engine consumes complete price observations and returns receipt-backed metrics. "
        "For sma_cross supply fast_window and slow_window. Prices are observed at close and signals "
        "execute on the next bar."
    )
    parameters = BacktestRequest.model_json_schema()

    def execute(self, **kwargs: Any) -> str:
        """Refuse execution outside a bound Desk computation.

        Args:
            **kwargs: Unbound tool arguments.

        Returns:
            An error envelope.
        """
        return _error("Declarative backtest requires a Desk evidence binding")
