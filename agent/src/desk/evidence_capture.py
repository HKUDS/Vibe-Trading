"""Capture Desk observations while preserving the common loop's JSON protocol."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Any

from src.utils.file_hash import file_sha256
from src.agent.tools import BaseTool, ToolRegistry
from src.config.limits import TOOL_RESULT_LIMIT
from src.product.tool_results import _is_tool_success, parse_tool_payload
from src.tools.redaction import RESULT_SINK, redact_payload, redact_tool_result
from src.tools.spawn_agent_tool import _WorkspaceTool, child_exclusion
from src.tools.workspace_writes import workspace_call_id

from .contracts import ArtifactRef, EvidenceKind, EvidenceRecord
from .frozen import _availability
from .ledger import (
    FileEvidenceLedger, _atomic_write_json, _computation_binding, _digest, _json_value, _row_at_cutoff,
    evidence_content_hash,
)
from .figures import _exact_path, _record_path, _value_at
from .markdown import _record_value, _show_path

_MARKER = "_desk_evidence"
_LEAD = "lead"
_LOCAL_FROZEN_TOOLS = frozenset({"read_file", "load_skill", "quantlib_call", "backtest", "write_file"})
_FROZEN_WORKSPACE_ARGS = frozenset({"run_dir", "export_csv"})
_SUMMARY_CHARS = 160
_PATH_HINTS = 12
_EVIDENCE_ID = re.compile(r"E[1-9]\d*")
_ABSENT = object()


def _delivery_key(content: str) -> str:
    tag, newline, tail = content.partition("\n")
    if newline and tag.startswith("[E") and tag.endswith("]"):
        return _digest((tag, parse_tool_payload(tail) or tail))
    return _digest(parse_tool_payload(content) or content)


def _field_examples(value: object, path: tuple = ()):
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not key.startswith("_"):
                yield from _field_examples(item, (*path, key))
    elif isinstance(value, (list, tuple)) and value:
        yield from _field_examples(value[0], (*path, 0))
    elif path:
        yield _show_path(path)


def _available_paths(root: object) -> str:
    """Name the paths a reader can select, so a missed path can be corrected in one retry."""
    paths = list(islice(_field_examples(root), _PATH_HINTS + 1))
    return ", ".join(paths[:_PATH_HINTS]) + (", ..." if len(paths) > _PATH_HINTS else "")


def evidence_catalog(
    records: Mapping[str, EvidenceRecord], *, reply_chars: int = 0,
) -> list[dict[str, Any]]:
    """Describe ledger references with bounded summaries or verbatim handoffs.

    Args:
        records: Selected records in the order requested.
        reply_chars: Shared character allowance for text answers in this batch.
            A nonzero allowance returns prefixes with exact continuation offsets.

    Returns:
        Catalog metadata and short summaries for those records.
    """
    entries = []
    replies = {key for key, record in records.items()
               if record.source == "delegate_reply" and isinstance(record.value, str)}
    share = reply_chars // len(replies) if replies else 0
    sources = {k for k, row in records.items() if row.source != "delegate_reply"
               and row.kind in (EvidenceKind.OBSERVATION, EvidenceKind.COMPUTATION)} if share else set()
    for key, record in records.items():
        value = record.value
        if share and key in replies:
            summary = value[:share]
        elif isinstance(value, Mapping):
            summary = "Fields: " + ", ".join(str(field) for field in value if not field.startswith("_"))
            for path in _field_examples(value):
                if len(summary) + len(path) + 2 > _SUMMARY_CHARS:
                    break
                if path not in value:
                    summary += ", " + path
        else:
            summary = str(value)
        entries.append({
            "id": key, "tool": record.source, "subject": record.subject,
            "time": (record.observed_at or record.available_at or record.retrieved_at).isoformat(),
            "summary": summary if share and key in replies else " ".join(summary.split())[:_SUMMARY_CHARS],
        })
        if share and key in replies:
            from .arithmetic import check_handoff, research_state

            # A cut expression could be valid but mean something else.
            visible = summary if len(value) <= share else summary.rpartition("\n")[0]
            if checks := check_handoff(visible):
                entries[-1]["arithmetic_checks"] = checks
            if state := research_state(visible, sources):
                entries[-1]["analysis"] = state
        if share and key in replies and len(value) > share:
            entries[-1]["next_offset"] = share
    return entries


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
        self.deliveries: dict[tuple[str, str], dict[str, set[tuple]]] = {}
        self.presentations: dict[str, dict[str, frozenset[tuple]]] = {}
        self.origins: dict[str, tuple[str | None, int]] = {_LEAD: (None, 0)}
        self.provenance: dict[str, dict] = {}
        self._market_intervals: dict[str, str] = {}
        self.closed = False

    def close(self) -> None:
        """Seal the run's evidence and model presentation state."""
        with self.lock:
            self.closed = True

    def register_attempt(self, owner: str, group: str | None, generation: int) -> bool:
        """Record an attempt's origin before it can publish evidence.

        Args:
            owner: Unique attempt ID.
            group: Blind group from the playbook, if applicable.
            generation: Increasing dispatch number within the step.

        Returns:
            Whether evidence admission is still open.
        """
        with self.lock:
            if self.closed:
                return False
            self.origins[owner] = group, generation
            return True

    def blind_observations(self, records: Mapping[str, EvidenceRecord]) -> set[str]:
        """Find observations a blind batch can receive through the run ledger.

        Args:
            records: Reportable run observations and other evidence.

        Returns:
            IDs independently acquired by the lead. Frozen common data
            remains available through the separate replay bindings.
        """
        with self.lock:
            return {key for key, record in records.items() if record.kind is EvidenceKind.OBSERVATION
                    and self.provenance.get(key, {}).get("owner") == _LEAD}

    def capture(
        self, owner: str, source: str, arguments: dict, result: str, *, observation: bool,
        available_at: datetime | None,
    ) -> str | None:
        """Publish the redacted payload and return its short identifier.

        Args:
            owner: Lead or specific child attempt.
            source: Registered name of the successful tool.
            arguments: Effective tool parameters.
            result: Redacted result delivered by the tool.
            observation: Whether the tool reports independent research data.
            available_at: Latest verified availability of a frozen page.

        Returns:
            The allocated short ID, or None once evidence admission closes.
        """
        payload = parse_tool_payload(result)
        value = payload if payload is not None else result
        currency = value.get("currency") if isinstance(value, dict) else None
        subject = arguments.get("symbol") or arguments.get("ticker") or arguments.get("series_id") or ""
        if observation and not subject:
            codes = arguments.get("codes")
            subject = arguments.get("code") or (
                ", ".join(code for code in codes if isinstance(code, str)) if isinstance(codes, list) else ""
            )
        subject = str(redact_payload(subject, sink=RESULT_SINK))
        with self.lock:
            if self.closed:
                return None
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
            self._record_id(owner, short_id)
            if record.kind is EvidenceKind.OBSERVATION and source == "get_market_data":
                from src.tools.market_data_tool import _canonicalize_interval

                interval = _canonicalize_interval(str(arguments.get("interval") or "1D").strip())
                if interval is not None:
                    self._market_intervals[short_id] = interval
            self._deliver(owner, f"[{short_id}]\n{result}", {short_id: {()}})
            return short_id

    def market_inputs(self, records: Sequence[EvidenceRecord]) -> dict[str, tuple[str, Mapping]]:
        """Bind captured bar intervals to observations in an authorized projection.

        Args:
            records: Evidence visible to the requesting Desk agent.

        Returns:
            Observed intervals and corresponding market payloads.
        """
        with self.lock:
            return {
                record.evidence_id: (self._market_intervals[record.evidence_id], record.value)
                for record in records
                if record.evidence_id in self._market_intervals and isinstance(record.value, Mapping)
            }

    def _record_id(self, owner: str, short_id: str) -> str:
        self.count += 1
        self.by_owner.setdefault(owner, []).append(short_id)
        group, generation = self.origins.get(owner, (None, 0))
        self.provenance[short_id] = {"owner": owner, "blind_group": group, "generation": generation}
        _atomic_write_json(self.ledger.run_dir / "lead-evidence-origins.json", self.provenance)
        if call_id := workspace_call_id.get():
            self.calls[owner, call_id] = short_id
        return short_id

    def share(self, owner: str, workspace: Path, shared: Mapping, *, receipt: str | None = None) -> None:
        """Grant a child the exact IDs in its sealed run-local catalog.

        Args:
            owner: Child attempt ID.
            workspace: This child's workspace.
            shared: Catalog entries indexed by short evidence ID.
            receipt: Host-generated follow-up ID for a separate immutable catalog.
        """
        with self.lock:
            if self.closed:
                raise ValueError("Desk evidence is sealed")
            self.grants[owner] = True
            if shared:
                if receipt is not None and (len(receipt) != 32 or any(ch not in "0123456789abcdef" for ch in receipt)):
                    raise ValueError("Invalid collaboration receipt")
                locator = f"shared-evidence-{receipt}.json" if receipt else "shared-evidence.json"
                ref = ArtifactRef(
                    node_id=_LEAD, port="shared_evidence", schema="desk_evidence_catalog/v1", revision=1,
                    locator=locator, content_hash=_digest(shared), snapshot_id=self.head,
                )
                _atomic_write_json(workspace / ref.locator, shared)
                self.head = self.ledger._grant_citations(ref, tuple(shared), node_id=owner).snapshot_id

    def _deliver(self, owner: str, content: str, fields: dict[str, set[tuple]]) -> None:
        if not self.closed:
            self.deliveries[owner, _delivery_key(content)] = fields

    def request_presentation(self, owner: str, messages: list[dict]) -> dict[str, frozenset[tuple]]:
        """Freeze the exact delivered fields in a single model request.

        Args:
            owner: Agent receiving the tool results.
            messages: Model-facing messages after tool delivery and compaction.

        Returns:
            Immutable field sets keyed by short evidence ID.
        """
        presented: dict[str, set[tuple]] = {}
        with self.lock:
            for message in messages:
                content = message.get("content")
                if message.get("role") != "tool" or not isinstance(content, str):
                    continue
                for key, fields in self.deliveries.get((owner, _delivery_key(content)), {}).items():
                    presented.setdefault(key, set()).update(fields)
        return {key: frozenset(fields) for key, fields in presented.items()}

    def record_presentation(self, owner: str, presented: dict[str, frozenset[tuple]]) -> None:
        """Replace an agent's presentation with its successful response context.

        Args:
            owner: Agent receiving the response.
            presented: Frozen field sets for that request.
        """
        with self.lock:
            if not self.closed:
                self.presentations[owner] = presented

    def report_presentation(self) -> dict[str, set[tuple]]:
        """Return the fields in each agent's latest successful turn.

        Returns:
            Union of actual presentations within the run.
        """
        presented: dict[str, set[tuple]] = {}
        with self.lock:
            for request in self.presentations.values():
                for key, fields in request.items():
                    presented.setdefault(key, set()).update(fields)
        return presented

    def computation(self, owner: str, name: str, data, snapshot_id: str) -> str | None:
        """Bind a real computation receipt to its input snapshot and publish it."""
        receipt_path = data.directory / "receipt.json"
        with self.lock:
            if self.closed:
                return None
            short_id = f"E{self.count + 1}"
            ref = ArtifactRef(
                node_id=owner, port="execution_receipt", schema="compute_receipt/v1", revision=1,
                # The compute runner resolves the run root (e.g. /tmp on macOS).
                locator=str(receipt_path.relative_to(self.ledger.run_dir.parent.resolve())),
                snapshot_id=snapshot_id,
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
            ref = replace(ref, content_hash=file_sha256(receipt_path))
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

    def records(self, owner: str = _LEAD) -> dict[str, EvidenceRecord]:
        """Project committed evidence within the named agent's permissions.

        Args:
            owner: Agent making the request.

        Returns:
            Authorized evidence by short ID.
        """
        with self.lock:
            return {
                row.evidence_id: row for row in self.ledger.project(self.head, node_id=owner).records
            }



class _ReadEvidenceTool(BaseTool):
    name = "read_evidence"
    description = (
        "Read original evidence or a delegated answer using the catalog's E IDs. "
        "Select exact paths for large observations (e.g. close, bars[0].close). "
        "For next_offsets, continue each listed ID separately using offset."
    )
    is_readonly = True
    parameters = {
        "type": "object",
        "properties": {
            "ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            "fields": {"type": "array", "minItems": 1, "items": {"type": "string"},
                       "description": "Exact paths applied to each ID. Omit to read whole values."},
            "offset": {"type": "integer", "minimum": 0,
                       "description": "Continue a single paged text answer at its next_offset."},
        },
        "required": ["ids"],
    }

    def __init__(self, owner: str, capture: EvidenceCapture, blocked: Callable[[], bool]) -> None:
        self._owner = owner
        self._capture = capture
        self._blocked = blocked

    def execute(self, **kwargs: Any) -> str:
        """Return original evidence or the fields selected by the caller."""
        if self._blocked():
            return _error("Desk agent stopped before the evidence read")
        ids = kwargs.get("ids")
        fields = kwargs.get("fields")
        offset = kwargs.get("offset", 0)
        if (not isinstance(ids, list) or not ids
                or not all(isinstance(key, str) and _EVIDENCE_ID.fullmatch(key) for key in ids)):
            return _error("Read evidence requires short E IDs")
        if fields is not None and (
            not isinstance(fields, list) or not fields or not all(isinstance(field, str) for field in fields)
        ):
            return _error("Evidence fields must be a list of exact paths")
        paths = {field: _exact_path(field) for field in fields or ()}
        if any(not path and not field.startswith("/") for field, path in paths.items()):
            return _error("Invalid evidence field path")
        records = self._capture.records(self._owner)
        if not records.keys() >= set(ids):
            return _error("Requested evidence is unavailable to this agent")
        if "offset" in kwargs and (
            type(offset) is not int or offset < 0 or paths or len(ids) != 1
            or not isinstance(records[ids[0]].value, str) or offset >= len(records[ids[0]].value)
        ):
            return _error("The offset must address a single text record")
        entries = {}
        presented = {}
        missing = {}
        hints = {}
        for key in dict.fromkeys(ids):
            record = records[key]
            if not paths:
                entries[key] = record.value
                presented[key] = {()}
                continue
            selected = {}
            selected_paths = set()
            root = _record_value(record)
            for name in paths:
                path = _record_path(root, name)
                if not path:
                    return _error("Invalid evidence field path")
                found = _value_at(root, path, missing=_ABSENT)
                if found is not _ABSENT:
                    selected[name] = found
                    selected_paths.add(path)
            if len(selected) < len(paths):
                missing[key] = [name for name in paths if name not in selected]
                hints[key] = _available_paths(root)
            entries[key] = selected
            presented[key] = selected_paths
        # An empty ok result reads as "no data" and the agent guesses again.
        if paths and not any(entries.values()):
            if len(hints) == 1:
                key, shown = next(iter(hints.items()))
                return _error(f"Evidence {key} has none of the requested fields; available paths include: {shown}")
            return _error(
                "Evidence reads matched none of the requested fields; available paths include: "
                + "; ".join(f"{key}: {shown}" for key, shown in hints.items())
            )
        result = _encode_read(entries, **({"missing": missing, "available_paths": hints} if missing else {}))
        if offset or len(result) > TOOL_RESULT_LIMIT:
            key = ids[0]
            if not paths and len(entries) == 1 and isinstance(entries[key], str):
                result = _page_text(key, entries[key], offset)
                presented[key] = {("value", offset)}
            elif not paths and len(entries) > 1 and (page := _group_page(entries)) is not None:
                result, offsets = page
                for item in offsets:
                    presented[item] = {("value", 0)}
            else:
                single = len(entries) == 1
                advice = "narrower field paths" if single else "fewer IDs or narrower field paths"
                if single:
                    advice += f". Available paths include: {_available_paths(_record_value(records[key]))}"
                return _error(f"Evidence read is too large; request {advice}")
        with self._capture.lock:
            self._capture._deliver(self._owner, result, presented)
        return result


def _encode_read(entries: dict, **extra) -> str:
    # Match the redaction and artifact delivery path. Compact separators
    # undercount the final page and can replace it with a file receipt.
    return json.dumps({"status": "ok", "evidence": entries, **extra}, ensure_ascii=False, default=_json_value)


def _group_page(entries: dict) -> tuple[str, dict[str, int]] | None:
    """Fit equal text prefixes alongside intact observations, or refuse the whole read."""
    texts = {key: value for key, value in entries.items() if isinstance(value, str)}
    if not texts:
        return None
    low, high = 1, min(TOOL_RESULT_LIMIT, max(map(len, texts.values())))
    best = None
    while low <= high:
        end = (low + high) // 2
        offsets = {key: end for key, text in texts.items() if len(text) > end}
        page = {**entries, **{key: texts[key][:end] for key in offsets}}
        encoded = _encode_read(page, next_offsets=offsets)
        if len(encoded) <= TOOL_RESULT_LIMIT:
            best = encoded, offsets
            low = end + 1
        else:
            high = end - 1
    return best


def _page_text(key: str, text: str, offset: int) -> str:
    low, high = offset + 1, min(len(text), offset + TOOL_RESULT_LIMIT)
    while low < high:
        end = (low + high + 1) // 2
        if len(_encode_read({key: text[offset:end]}, next_offset=end)) <= TOOL_RESULT_LIMIT:
            low = end
        else:
            high = end - 1
    return _encode_read({key: text[offset:low]}, next_offset=low if low < len(text) else None)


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
        if self.name == "edit_file":
            from .handoffs import _inside

            try:
                args["path"] = str(_inside(self._workspace, args.get("path"), exists=True))
            except (TypeError, ValueError):
                return _error("Edit an existing research file inside the current role workspace")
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
        if short_id is None:
            return _error("Desk evidence is sealed")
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
            copy(tool), workspace, owner=owner, capture=capture, frozen=frozen,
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
