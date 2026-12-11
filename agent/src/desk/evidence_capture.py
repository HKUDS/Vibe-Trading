"""Capture Desk observations while preserving the common loop's JSON protocol."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Any

from src.agent.tools import BaseTool, ToolRegistry
from src.product.tool_results import _is_tool_success, parse_tool_payload
from src.tools.redaction import RESULT_SINK, redact_payload, redact_tool_result
from src.tools.spawn_agent_tool import _WorkspaceTool, child_exclusion
from src.tools.workspace_writes import workspace_call_id

from .contracts import ArtifactRef, EvidenceKind, EvidenceRecord
from .frozen import _availability
from .ledger import (
    FileEvidenceLedger, _atomic_write_json, _computation_binding, _digest, _row_at_cutoff, evidence_content_hash,
)

_MARKER = "_desk_evidence"
_LEAD = "lead"
_LOCAL_FROZEN_TOOLS = frozenset({"read_file", "load_skill", "quantlib_call", "backtest", "write_file"})
_FROZEN_WORKSPACE_ARGS = frozenset({"run_dir", "export_csv"})


@dataclass(frozen=True, slots=True)
class FrozenReplay:
    """Bind trusted replay handlers and their market contracts to one cutoff.

    Args:
        as_of: Timezone-aware cutoff of the validated snapshot.
        handlers: Frozen tool handlers taking policy-checked arguments.
        market_contracts: Declared market sources and intervals.
        tools: Optional read-only frozen schema bindings from the snapshot.

    Raises:
        ValueError: If the cutoff or handler mapping is invalid.
    """

    as_of: datetime
    handlers: Mapping[str, Callable[[dict], str]]
    market_contracts: frozenset[tuple[str, str]] = frozenset()
    tools: Mapping[str, BaseTool] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.as_of.utcoffset() is None or not all(
            isinstance(name, str) and callable(handler) for name, handler in self.handlers.items()
        ):
            raise ValueError("Desk replay requires an aware cutoff and named handlers")
        if not all(
            name in self.handlers and isinstance(tool, BaseTool) and tool.name == name and tool.is_readonly
            and child_exclusion(tool) is None for name, tool in self.tools.items()
        ):
            raise ValueError("Desk replay schemas must match read-only frozen handlers")
        object.__setattr__(self, "tools", MappingProxyType(dict(self.tools)))
        object.__setattr__(self, "handlers", MappingProxyType(dict(self.handlers)))
        object.__setattr__(self, "market_contracts", frozenset(self.market_contracts))


class EvidenceCapture:
    """Own one ledger writer and assign consecutive short IDs across concurrent tools.

    Args:
        ledger: Run-local evidence ledger.
        grants: Dynamic authorization map owned by this run and shared with the ledger.
    """

    def __init__(self, ledger: FileEvidenceLedger, grants: dict[str, bool]) -> None:
        self.ledger = ledger
        self.grants = grants
        self.lock = Lock()
        self.head = ledger.publish((), parent_snapshot_id=None).snapshot_id
        self.count = 0
        self.by_owner: dict[str, list[str]] = {}
        self.calls: dict[tuple[str, str], str] = {}

    def capture(
        self, owner: str, source: str, arguments: dict, result: str, *, observation: bool,
        available_at: datetime | None,
    ) -> str:
        """Publish the redacted payload and return its short identifier.

        Args:
            owner: Lead or specific child attempt.
            source: Registered name of the successful tool.
            arguments: Effective tool parameters.
            result: Redacted result delivered by the tool.
            observation: Whether the tool reports independent research data.
            available_at: Latest verified availability of a frozen page.

        Returns:
            The allocated short ID.
        """
        payload = parse_tool_payload(result)
        value = payload if payload is not None else result
        currency = value.get("currency") if isinstance(value, dict) else None
        subject = arguments.get("symbol") or arguments.get("ticker") or arguments.get("series_id") or ""
        subject = str(redact_payload(subject, sink=RESULT_SINK))
        with self.lock:
            short_id = f"E{self.count + 1}"
            record = EvidenceRecord(
                evidence_id=short_id,
                kind=EvidenceKind.OBSERVATION if observation and payload is not None else EvidenceKind.ANALYSIS,
                subject=subject, source=source, locator=f"tool:{source}",
                value=value, retrieved_at=datetime.now(timezone.utc),
                available_at=available_at or min(datetime.now(timezone.utc), self.ledger.as_of),
                currency=currency if isinstance(currency, str) else None,
                content_hash="", visibility=frozenset({_LEAD, owner}),
            )
            record = replace(record, content_hash=evidence_content_hash(record))
            self.head = self.ledger.publish((record,), parent_snapshot_id=self.head).snapshot_id
            return self._record_id(owner, short_id)

    def _record_id(self, owner: str, short_id: str) -> str:
        self.count += 1
        self.by_owner.setdefault(owner, []).append(short_id)
        if call_id := workspace_call_id.get():
            self.calls[owner, call_id] = short_id
        return short_id

    def share(self, owner: str, workspace: Path, shared: Mapping) -> None:
        """Grant a particular child the exact evidence selected before its batch."""
        with self.lock:
            self.grants[owner] = True
            if shared:
                ref = ArtifactRef(
                    node_id=_LEAD, port="shared_evidence", schema="desk_shared/v1", revision=1,
                    locator="shared-evidence.json", content_hash=_digest(shared), snapshot_id=self.head,
                )
                _atomic_write_json(workspace / ref.locator, shared)
                self.head = self.ledger._grant_citations(ref, tuple(shared), node_id=owner).snapshot_id

    def computation(self, owner: str, name: str, data, snapshot_id: str) -> str:
        """Bind a real computation receipt to its input snapshot and publish it."""
        receipt_path = data.directory / "receipt.json"
        with self.lock:
            short_id = f"E{self.count + 1}"
            ref = ArtifactRef(
                node_id=owner, port="execution_receipt", schema="compute_receipt/v1", revision=1,
                locator=str(receipt_path.relative_to(self.ledger.run_dir.parent)), snapshot_id=snapshot_id,
                content_hash="",
            )
            recorded = datetime.now(timezone.utc)
            record = EvidenceRecord(
                evidence_id=short_id, kind=EvidenceKind.COMPUTATION, subject=owner, source=name,
                locator=ref.locator, field=name, value=data.metrics, visibility=frozenset({_LEAD, owner}),
                parent_evidence_ids=data.parent_ids, retrieved_at=recorded,
                available_at=min(recorded, self.ledger.as_of), execution_receipt=ref, content_hash="",
            )
            manifest = json.loads(receipt_path.read_text(encoding="utf-8"))
            manifest["evidence"] = _computation_binding(record, snapshot_id)
            _atomic_write_json(receipt_path, manifest)
            ref = replace(ref, content_hash=sha256(receipt_path.read_bytes()).hexdigest())
            record = replace(record, execution_receipt=ref)
            self.head = self.ledger._publish_computation(
                replace(record, content_hash=evidence_content_hash(record)),
            ).snapshot_id
            return self._record_id(owner, short_id)

    def ids(self, owner: str) -> tuple[str, ...]:
        """Return the evidence IDs produced by this owner in publication order."""
        with self.lock:
            return tuple(self.by_owner.get(owner, ()))

    def evidence_id_for_call(self, owner: str, call_id: str) -> str | None:
        """Resolve the evidence label for a recorded tool call in this agent only."""
        with self.lock:
            return self.calls.get((owner, call_id))

    def records(self) -> dict[str, EvidenceRecord]:
        """Project the committed evidence available to the lead."""
        with self.lock:
            return {
                row.evidence_id: row for row in self.ledger.project(self.head, node_id=_LEAD).records
            }


class _CaptureTool(_WorkspaceTool):
    def __init__(
        self, tool: BaseTool, workspace: Path, *, owner: str, capture: EvidenceCapture,
        frozen: FrozenReplay | None, observation: bool, stopped: Callable[[], bool],
        read_root: Path | None = None, tools_blocked: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(tool, workspace, pin_undeclared=True)
        self._owner = owner
        self._capture = capture
        self._frozen = frozen
        self._observation = observation
        self._stopped = stopped
        self._tools_blocked = tools_blocked
        self._read_root = read_root.resolve() if read_root else self._workspace

    def _cannot_start(self) -> bool:
        return self._stopped() or (self._tools_blocked is not None and self._tools_blocked())

    def to_openai_schema(self) -> dict:
        """Keep the replay pagination contract while hiding live export arguments."""
        if self._frozen is None or self.name in _LOCAL_FROZEN_TOOLS:
            return super().to_openai_schema()
        frozen_tool = getattr(self._frozen, "tools", {}).get(self.name)
        schema = deepcopy(frozen_tool.to_openai_schema() if frozen_tool else super().to_openai_schema())
        params = schema["function"]["parameters"]
        for name in _FROZEN_WORKSPACE_ARGS:
            params.get("properties", {}).pop(name, None)
        params["required"] = [name for name in params.get("required", []) if name not in _FROZEN_WORKSPACE_ARGS]
        return schema

    def execute(self, **kwargs: Any) -> str:
        """Run and capture an admitted live or frozen tool."""
        if self._cannot_start():
            return _error("Desk agent stopped before the tool started")
        args, refusal = self.workspace_arguments(kwargs)
        if refusal:
            return _error(refusal)
        if self.name == "read_file":
            path = Path(args.get("path") or ".")
            selected = (self._read_root / path).resolve()
            if not selected.is_relative_to(self._read_root):
                return _error("File must be inside this Desk workspace")
            # Absolute, validated paths also disable ReadFileTool's skill fallback.
            args.update(path=str(selected), run_dir=str(self._read_root))

        available = None
        if self._frozen is not None and self.name not in _LOCAL_FROZEN_TOOLS:
            args = {key: value for key, value in args.items() if key not in _FROZEN_WORKSPACE_ARGS}
            raw = self._frozen.handlers[self.name](args)
            if not (payload := parse_tool_payload(raw)):
                return _error("Frozen replay requires a structured result")
            if not _is_tool_success(raw) or payload.get("error"):
                return raw
            try:
                available = _availability(
                    self.name, payload, args, market_contracts=self._frozen.market_contracts,
                )
                if (available and available > self._frozen.as_of) or _row_at_cutoff(
                    payload, self._frozen.as_of,
                ) is not payload:
                    raise ValueError("Page outside the cutoff")
            except (AttributeError, KeyError, TypeError, ValueError):
                return _error("Frozen page has invalid availability at the Desk cutoff")
        else:
            raw = self._tool.execute(**args)

        return self._record(args, raw, available)

    def _record(self, args: dict, raw: str, available: datetime | None = None) -> str:
        safe = redact_tool_result(raw, preserve_format=True)
        if not safe.strip() or not _is_tool_success(safe):
            return safe
        payload = parse_tool_payload(safe)
        if payload is not None:
            if payload.get("error"):
                return safe
            payload.pop(_MARKER, None)
            safe = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if self._stopped():
            return _error("Desk agent stopped before the tool result was delivered")
        short_id = self._capture.capture(
            self._owner, self.name, args, safe, observation=self._observation, available_at=available,
        )
        if payload is None:
            return f"[{short_id}]\n{safe}"
        return json.dumps({_MARKER: short_id, **payload}, ensure_ascii=False, separators=(",", ":"))


def _error(reason: str) -> str:
    return json.dumps({"status": "error", "error": reason})


def capture_registry(
    base: ToolRegistry, workspace: Path, names: set[str], *, owner: str,
    capture: EvidenceCapture, frozen: FrozenReplay | None, observations: set[str],
    stopped: Callable[[], bool], read_root: Path | None = None,
    tools_blocked: Callable[[], bool] | None = None,
) -> ToolRegistry:
    """Assemble an isolated, capture-enabled projection of local tool bindings.

    Args:
        base: Local tools and their operator policy.
        workspace: Run or child workspace.
        names: Tools allowed for this agent.
        owner: Evidence producer ID.
        capture: Shared capture ledger.
        frozen: Replay bindings for historical data calls.
        observations: Names that report independent research data.
        stopped: Local or run cancellation and deadline predicate.
        read_root: Optional request file root. Defaults to the agent workspace.
        tools_blocked: Budget predicate to check before starting a tool.

    Returns:
        Fresh registry with no parent hooks, memory tools, or child delegation.
    """
    registry = ToolRegistry(policy=base.policy)
    for name in sorted(names):
        tool = base.get(name)
        if tool is None or base.policy.denies(name) or child_exclusion(tool) is not None:
            continue
        if frozen is not None and name not in _LOCAL_FROZEN_TOOLS and name not in frozen.handlers:
            continue
        # Product delivery must see the original JSON shape for identity and
        # file handling. The provider adapter translates the reserved ID.
        wrapped = _CaptureTool(
            copy(tool), workspace.resolve(), owner=owner, capture=capture, frozen=frozen,
            observation=name in observations, stopped=stopped, read_root=read_root, tools_blocked=tools_blocked,
        )
        registry.register(wrapped)
    return registry


def evidence_messages(messages: list[dict], label: Callable[[str], str | None]) -> list[dict]:
    """Prefix each captured tool result immediately before provider submission.

    Args:
        messages: Messages from the common loop after structured tool delivery.
        label: Resolver for results whose reserved field was removed during offload.

    Returns:
        Messages with model-facing prefixes and no internal marker field.
    """
    result = []
    for message in messages:
        if message.get("role") == "tool" and isinstance(message.get("content"), str):
            payload = parse_tool_payload(message["content"])
            marker = payload.pop(_MARKER, None) if payload is not None else None
            if isinstance(marker, str) and re.fullmatch(r"E[1-9]\d*", marker):
                tail = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                message = {**message, "content": f"[{marker}]\n{tail}"}
            elif (marker := label(message.get("tool_call_id", ""))) is not None:
                if not message["content"].startswith(f"[{marker}]\n"):
                    message = {**message, "content": f"[{marker}]\n{message['content']}"}
        result.append(message)
    return result
