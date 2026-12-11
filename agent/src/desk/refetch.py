"""Run-scoped tickets and limits for on-demand Desk evidence collection."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import TIMEOUT_MAX, Condition, Thread, Timer
from time import monotonic
from types import MappingProxyType
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.tools.redaction import redact_text

from .collection import _failure_reason
from .contracts import DeskNode, EvidenceKind, EvidenceRecord, NodeKind, RefetchRequest, RefetchSelector
from .ledger import FileEvidenceLedger, _ROW_TIMES, _atomic_write_json, evidence_content_hash


_LOGGER = logging.getLogger(__name__)
_ROLE_KINDS = frozenset({NodeKind.ROLE, NodeKind.REVIEW, NodeKind.CHAIR})
_REFETCH_KINDS = _ROLE_KINDS | {NodeKind.DEBATE}
_TIMEOUT_REASON = "Refetch timed out"
_SCOPED_TOOLS = frozenset({"get_market_data", "get_macro_series"})
_FROZEN_SCOPED_TOOLS = _SCOPED_TOOLS | {"get_sec_filings"}
_SCOPE_ERROR = "Tool arguments do not match the authorized refetch scope"
_OBSERVATION_TIMES = ("observed_at", "timestamp", "datetime", "time", "trade_date", "date")
_REFETCH_TIMES = _ROW_TIMES | set(_OBSERVATION_TIMES)
_MARKET_PROVENANCE = frozenset({
    "source", "requested_source", "detected_source", "fallback_used", "currency_conversion", "volume_unit",
    "adjustment", "quote_currency", "quote_currency_basis", "timezone", "timestamp_basis",
})


@dataclass(frozen=True, slots=True, kw_only=True)
class RefetchLimits:
    """Configure the admission and execution limits for late collection.

    Attributes:
        per_role_node: Attempts allowed per role, review or chair node.
        per_debate_node: Attempts shared by both seats of one debate node.
        max_subjects: Maximum number of subjects in a selector.
        max_records: Maximum number of records in one fetch result.
        fetch_timeout: Deadline for one fetcher invocation, in seconds.

    Raises:
        ValueError: If a count is negative or the deadline is invalid.
    """

    per_role_node: int
    per_debate_node: int
    max_subjects: int
    max_records: int
    fetch_timeout: float

    def __post_init__(self) -> None:
        for name in ("per_role_node", "per_debate_node", "max_subjects", "max_records"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        timeout = self.fetch_timeout
        if type(timeout) not in (int, float) or not 0 < timeout <= TIMEOUT_MAX:
            raise ValueError("fetch_timeout must be positive and supported by the timer")


DEFAULT_REFETCH_LIMITS = RefetchLimits(
    per_role_node=1,
    per_debate_node=1,
    max_subjects=50,
    max_records=2_000,
    fetch_timeout=60,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RefetchTicket:
    """Serializable status of one node's declared evidence request.

    Attributes:
        ticket_id: Persistent identifier used for lookup and waiting.
        need_id: Declared need selected by the requester.
        node_id: Graph node that submitted the request.
        status: Whether the request is pending, done, refused or failed.
        snapshot_id: Published result or failure snapshot, if any.
        reason: Refusal or failure description, if any.
    """

    ticket_id: str
    need_id: str
    node_id: str
    status: Literal["pending", "done", "refused", "failed"]
    snapshot_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _Fetch:
    fetch_id: str
    surface: str
    tools: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Submission:
    ticket: RefetchTicket
    fetch: _Fetch | None
    port: str | None = None


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _within_refetch_window(observed: datetime, available: datetime, selector: RefetchSelector) -> bool:
    return (
        max(observed, available) <= selector.as_of
        and (selector.start is None or selector.start <= observed)
        and (selector.end is None or observed <= selector.end)
    )


@dataclass(frozen=True, slots=True)
class InjectedRefetchBatch:
    """Return sealed scalar observations under the same selector as replay.

    Args:
        rows: Observations carrying subject, field, observed_at and available_at
            on each record. Time bounds are inclusive and apply to observed_at.
        fields: Trusted mapping from selector field names to record field names.
    """

    rows: tuple[EvidenceRecord, ...]
    fields: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))

    def _scope(self, selector: RefetchSelector) -> tuple[EvidenceRecord, ...]:
        if not isinstance(self.rows, tuple) or not set(selector.fields) <= self.fields.keys():
            raise ValueError("Injected refetch requires explicit selector field mappings")
        fields = {self.fields[key] for key in selector.fields}
        rows = tuple(
            row for row in self.rows
            if isinstance(row, EvidenceRecord) and row.kind is EvidenceKind.OBSERVATION
            and row.field in fields and row.subject in selector.subjects
            and row.value is not None and type(row.value) in (int, float, str, bool)
            and row.observed_at is not None and row.available_at is not None
            and _within_refetch_window(row.observed_at, row.available_at, selector)
            and (selector.currency is None or row.currency == selector.currency)
            and (selector.adjustment is None or row.adjustment == selector.adjustment)
        )
        if selector.interval is not None or selector.venue is not None:
            raise ValueError("Injected rows cannot verify interval or venue qualifiers")
        return rows


def _replay_rows(tool: str, payload: Mapping) -> list:
    if tool == "get_market_data":
        return [
            row for symbol, panel in payload.items()
            if not symbol.startswith("_") and isinstance(panel, (list, tuple)) for row in panel
        ]
    if tool == "get_sec_filings":
        data = payload.get("data", {})
        if not isinstance(data, Mapping):
            return []
        return [data["filing"]] if "filing" in data else data.get("filings", [])
    if tool == "get_macro_series":
        return payload.get("data", {}).get("observations", [])
    return [payload]


def _replay_time(row: Mapping) -> datetime:
    stamp = datetime.fromisoformat(row.get("available_at"))
    if stamp.utcoffset() is None:
        raise ValueError("Frozen rows require timezone-aware availability")
    return stamp


def _replay_available_at(tool: str, payload: object) -> datetime:
    if not isinstance(payload, Mapping):
        raise ValueError("Frozen observations require a timestamped envelope")
    return max(_replay_time(row) for row in _replay_rows(tool, payload))


def _normalize_selector(selector: RefetchSelector, as_of: datetime) -> RefetchSelector:
    qualifiers = {}
    for name in ("venue", "interval", "currency", "adjustment"):
        value = getattr(selector, name)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Invalid selector {name}")
            qualifiers[name] = value.strip()
    cutoff = _utc(selector.as_of) if selector.as_of is not None else as_of
    start = _utc(selector.start) if selector.start is not None else None
    end = _utc(selector.end) if selector.end is not None else None
    if cutoff > as_of or any(bound > cutoff for bound in (start, end) if bound is not None):
        raise ValueError("Selector time exceeds the applicable as_of cutoff")
    return replace(
        selector,
        subjects=tuple(sorted({value.strip() for value in selector.subjects})),
        fields=tuple(sorted({value.strip() for value in selector.fields})),
        as_of=cutoff,
        start=start,
        end=end,
        **qualifiers,
    )


def _scoped_arguments(tool: str | None, arguments: dict, selector: RefetchSelector, *, frozen: bool = False) -> dict:
    if frozen and tool == "get_sec_filings":
        if (
            {str(arguments.get("ticker", "")).upper().removesuffix(".US")}
            != {subject.upper().removesuffix(".US") for subject in selector.subjects}
            or any((selector.venue, selector.currency, selector.interval, selector.adjustment))
        ):
            raise ValueError(_SCOPE_ERROR)
        limit = arguments.get("limit", selector.limit)
        if type(limit) is not int or not 1 <= limit <= selector.limit:
            raise ValueError(_SCOPE_ERROR)
        return {**arguments, "limit": limit}
    if tool not in _SCOPED_TOOLS:
        raise ValueError("Tool cannot enforce a bounded Desk refetch scope")
    if selector.start is None or selector.end is None or selector.venue or selector.currency:
        raise ValueError(_SCOPE_ERROR)
    from src.tools.market_data_tool import _canonicalize_interval, _valid_iso_date

    args = arguments.copy()
    for name, bound in (("start_date", selector.start), ("end_date", selector.end)):
        value = args.get(name, "").strip()
        if not _valid_iso_date(value):
            raise ValueError(_SCOPE_ERROR)
        # These two adapters accept calendar dates only. Validate the transport
        # bucket here and enforce the actual instants on the returned rows.
        midnight = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        if not midnight <= bound < midnight + timedelta(days=1):
            raise ValueError(_SCOPE_ERROR)
        args[name] = value
    if tool == "get_macro_series":
        from src.tools.fred_macro_tool import _MAX_LIMIT

        series_id = args.get("series_id", "").strip().upper()
        if (
            not series_id or {series_id} != {subject.upper() for subject in selector.subjects}
            or selector.interval or selector.adjustment
        ):
            raise ValueError(_SCOPE_ERROR)
        cap = min(_MAX_LIMIT, selector.limit)
        limit = args.get("limit", cap)
        if type(limit) is not int or not 1 <= limit <= cap:
            raise ValueError(_SCOPE_ERROR)
        return {**args, "series_id": series_id, "limit": limit}

    codes = [code.strip() for code in args["codes"]]
    interval = _canonicalize_interval(args.get("interval", "1D").strip())
    if (
        not all(codes) or len(set(codes)) != len(codes) or set(codes) != set(selector.subjects)
        or not interval or (selector.interval and _canonicalize_interval(selector.interval) != interval)
        or (selector.adjustment and args.get("adjustment") != selector.adjustment)
        or "warmup_start_date" in args
    ):
        raise ValueError(_SCOPE_ERROR)
    per_symbol = selector.limit // len(codes)
    # The market sampler can pin the final bar in addition to max_rows.
    cap = per_symbol - 1
    if frozen:
        cap = selector.limit
    elif per_symbol == 1 and args["start_date"] == args["end_date"] and interval in {"1D", "1W", "1M"}:
        cap = 1
    max_rows = args.get("max_rows", cap)
    if type(max_rows) is not int or not 1 <= max_rows <= cap:
        raise ValueError(_SCOPE_ERROR)
    return {**args, "codes": sorted(codes), "interval": interval, "max_rows": max_rows}


def _scoped_rows(rows, selector: RefetchSelector, *, zone: timezone | ZoneInfo | None, frozen: bool = False) -> list[dict]:
    if not isinstance(rows, (tuple, list)):
        return []
    fields = set(selector.fields) - _REFETCH_TIMES
    retained = []
    cutoff = selector.as_of
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        values = {
            key: value for key, value in row.items()
            if key in fields and (value is None or type(value) in (str, int, float, bool))
        }
        if not any(value is not None for value in values.values()):
            continue
        times = {}
        for key in _REFETCH_TIMES & row.keys():
            if row[key] is None:
                continue
            try:
                stamp = datetime.fromisoformat(row[key])
                if stamp.tzinfo is None:
                    if zone is None:
                        break
                    stamp = stamp.replace(tzinfo=zone)
                    if stamp.utcoffset() != stamp.replace(fold=1).utcoffset():
                        break
                instant = _utc(stamp)
                if cutoff is not None and instant > cutoff:
                    break
                times[key] = instant
            except (TypeError, ValueError, OverflowError):
                break
        else:
            observed = next((times[key] for key in _OBSERVATION_TIMES if key in times), None)
            if frozen:
                # Replay bars are observed at their close, and SEC rows at acceptance.
                observed = times.get("available_at")
            available = times.get("available_at", observed)
            if observed is not None and _within_refetch_window(observed, available, selector):
                retained.append({**values, **{key: stamp.isoformat() for key, stamp in times.items()}})
    return retained


def _scoped_payload(
    tool: str, payload: object, selector: RefetchSelector, *, interval: str | None, frozen: bool = False,
) -> dict:
    if not isinstance(payload, Mapping):
        return {}
    if frozen and tool == "get_sec_filings":
        data = payload.get("data", {})
        if not isinstance(data, Mapping):
            return {}
        ticker = data.get("ticker", "")
        if not isinstance(ticker, str) or ticker.upper().removesuffix(".US") not in {
            subject.upper().removesuffix(".US") for subject in selector.subjects
        }:
            return {}
        if "filing" in data:
            stamp = _replay_time(data["filing"])
            rows = _scoped_rows(
                [{**row, "available_at": stamp.isoformat()} for row in data["excerpts"]],
                selector, zone=None, frozen=True,
            )
            projected = {"filing": data["filing"], "excerpts": rows}
        else:
            rows = _scoped_rows(data.get("filings"), selector, zone=timezone.utc, frozen=True)
            projected = {"filings": rows}
        if not 0 < len(rows) <= selector.limit:
            return {}
        return {"source": payload.get("source"), "data": {"ticker": ticker, **projected}}
    if tool == "get_macro_series":
        data = payload.get("data")
        if not isinstance(data, Mapping) or str(data.get("series_id", "")).upper() not in {
            subject.upper() for subject in selector.subjects
        }:
            return {}
        rows = _scoped_rows(data.get("observations"), selector, zone=timezone.utc, frozen=frozen)
        if not rows or len(rows) > selector.limit:
            return {}
        envelope = {key: payload[key] for key in ("ok", "market", "source") if key in payload}
        return {**envelope, "data": {"series_id": data["series_id"], "observations": rows}}

    provenance = payload.get("_provenance")
    selected, sources = {}, {}
    for symbol in selector.subjects:
        panel = payload.get(symbol)
        rows = panel.get("data") if isinstance(panel, Mapping) else panel
        entry = provenance.get(symbol) if isinstance(provenance, Mapping) else None
        entry = entry if isinstance(entry, Mapping) else {}
        zone = timezone.utc if interval in {"1D", "1W", "1M"} else None
        if zone is None and isinstance(entry.get("timezone"), str):
            try:
                zone = ZoneInfo(entry["timezone"])
            except (ValueError, ZoneInfoNotFoundError):
                pass
        rows = _scoped_rows(rows, selector, zone=zone, frozen=frozen)
        if rows:
            selected[symbol] = rows
            sources[symbol] = {key: entry[key] for key in _MARKET_PROVENANCE & entry.keys()}
    if not selected or sum(map(len, selected.values())) > selector.limit:
        return {}
    return {**selected, "_provenance": sources}


class RefetchController:
    """Dispatch and persist refetches for the sole writer of a run's ledger.

    Args:
        ledger: Run ledger used for snapshot publication.
        fetcher: Callback receiving the normalized request and its tool domain.
            It may be called concurrently for different keys and must return
            sealed evidence with the visibility it can authorize.
        limits: Admission limits and per-fetch deadline.
        as_of: Fixed, timezone-aware cutoff of the run.
        nodes: Compiled nodes indexed by their node IDs.
        tool_domain: Optional current dispatch permissions for each node.
            With no callback, the node's declared tools form its domain.
        report_node_id: Optional report consumer. The fetcher must grant it
            visibility explicitly, and the runner validates bound citations.

    Raises:
        ValueError: If the cutoff or stored state is invalid.
        OSError: If interrupted submissions cannot be recovered from storage.
    """

    def __init__(
        self,
        ledger: FileEvidenceLedger,
        fetcher: Callable[[RefetchRequest, frozenset[str]], tuple[EvidenceRecord, ...]],
        *,
        limits: RefetchLimits,
        as_of: datetime,
        nodes: Mapping[str, DeskNode],
        tool_domain: Callable[[str], frozenset[str]] | None = None,
        report_node_id: str | None = None,
    ) -> None:
        if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
            raise ValueError("as_of must be a timezone-aware datetime")
        self._as_of = _utc(as_of)
        if self._as_of != ledger.as_of:
            raise ValueError("as_of must match the evidence ledger cutoff")
        self._ledger = ledger
        self._fetcher = fetcher
        self._limits = limits
        self._nodes = dict(nodes)
        self._domains = {
            node_id: frozenset(need.tool_name for need in node.data_requirements if need.tool_name is not None)
            for node_id, node in self._nodes.items()
        }
        self._tool_domain = tool_domain
        if report_node_id is not None and (
            report_node_id not in self._nodes or self._nodes[report_node_id].kind is not NodeKind.REPORT
        ):
            raise ValueError("Refetch report consumer must be the compiled report node")
        self._report_node_id = report_node_id
        self._path = ledger.run_dir / "refetch.json"
        self._changed = Condition()
        self._publication_errors: dict[str, Exception] = {}
        self._submissions, self._counts = self._load()

        interrupted = {
            entry.fetch for entry in self._submissions.values()
            if entry.fetch is not None and entry.ticket.status == "pending"
        }
        for fetch in sorted(interrupted, key=lambda item: item.fetch_id):
            self._publish(fetch, reason="Refetch interrupted by controller restart")
        if interrupted:
            self._save(self._submissions, self._counts)

    def submit(self, request: RefetchRequest) -> RefetchTicket:
        """Persist the idempotent submission and start work for a new key.

        Args:
            request: A request naming a compiled node's declared input need.

        Returns:
            The ticket as of submission, including any admission refusal.

        Raises:
            ValueError: If the request lacks a node ID or need ID.
            OSError: If the submission cannot be persisted.
            RuntimeError: If publication of this request's result failed.
        """
        if any(not isinstance(value, str) or not value for value in (request.node_id, request.need_id)):
            raise ValueError("Refetch requires non-empty node and need IDs")
        with self._changed:
            ticket = RefetchTicket(
                ticket_id=uuid4().hex, node_id=redact_text(request.node_id),
                need_id=redact_text(request.need_id), status="pending",
            )
            counts = self._counts.copy()
            dispatch = False
            fetch = None
            try:
                request, candidate = self._admit(request)
                for entry in self._submissions.values():
                    prior = entry.ticket
                    if entry.fetch is not None and (prior.node_id, prior.need_id) == (request.node_id, request.need_id):
                        if entry.fetch != candidate or (entry.port is not None and entry.port != request.port):
                            raise ValueError("Refetch conflicts with an admitted selector or tool arguments")
                        if entry.port is None and sum(
                            need.need_id == request.need_id for need in self._nodes[request.node_id].data_requirements
                        ) != 1:
                            raise ValueError("Refetch conflicts with an admitted selector or tool arguments")
                        return self._status(prior.ticket_id)
                quota = (
                    self._limits.per_debate_node if self._nodes[request.node_id].kind is NodeKind.DEBATE
                    else self._limits.per_role_node
                )
                if counts.get(request.node_id, 0) >= quota:
                    raise ValueError("Node refetch quota exhausted")
            except ValueError as exc:
                ticket = replace(ticket, status="refused", reason=redact_text(exc))
            else:
                fetch = candidate
                counts[request.node_id] = counts.get(request.node_id, 0) + 1
                for entry in self._submissions.values():
                    if entry.fetch == fetch:
                        shared = self._status(entry.ticket.ticket_id)
                        ticket = replace(ticket, status=shared.status, snapshot_id=shared.snapshot_id, reason=shared.reason)
                        break
                else:
                    dispatch = True

            submissions = {**self._submissions, ticket.ticket_id: _Submission(ticket, fetch, request.port if fetch is not None else None)}
            self._save(submissions, counts)
            self._submissions, self._counts = submissions, counts
            if dispatch and fetch is not None:
                self._start(request, fetch)
            return self._status(ticket.ticket_id)

    def status(self, ticket_id: str) -> RefetchTicket:
        """Read the current ticket without waiting.

        Args:
            ticket_id: Identifier returned by submit.

        Returns:
            The latest status of this ticket.

        Raises:
            KeyError: If the ticket is unknown.
            RuntimeError: If the ledger could not publish the result.
        """
        with self._changed:
            return self._status(ticket_id)

    def wait(self, ticket_id: str, timeout: float | None) -> RefetchTicket:
        """Wait for completion without changing the fetcher's deadline.

        Args:
            ticket_id: Identifier returned by submit.
            timeout: Maximum caller wait in seconds, or None to wait indefinitely.

        Returns:
            The terminal ticket, or the pending ticket when the caller wait expires.

        Raises:
            KeyError: If the ticket is unknown.
            RuntimeError: If the ledger could not publish the result.
        """
        with self._changed:
            self._changed.wait_for(lambda: self._status(ticket_id).status != "pending", timeout)
            return self._status(ticket_id)

    def _status(self, ticket_id: str) -> RefetchTicket:
        entry = self._submissions[ticket_id]
        if entry.fetch is not None:
            error = self._publication_errors.get(entry.fetch.fetch_id)
            if error is not None:
                raise RuntimeError("Could not publish refetch; reopen the run to recover") from error
        return entry.ticket

    def stop_pending(self) -> None:
        """Seal outstanding tickets without publishing evidence after execution stops.

        Raises:
            OSError: If the stopped tickets cannot be persisted.
        """
        with self._changed:
            submissions = {
                ticket_id: replace(entry, ticket=replace(entry.ticket, status="failed", reason="Refetch stopped"))
                if entry.ticket.status == "pending" else entry
                for ticket_id, entry in self._submissions.items()
            }
            if submissions != self._submissions:
                self._submissions = submissions
                self._changed.notify_all()
                self._save(submissions, self._counts)

    def _effective_domain(self, node_id: str) -> frozenset[str]:
        declared = self._domains[node_id]
        return declared if self._tool_domain is None else declared & self._tool_domain(node_id)

    def _admit(self, request: RefetchRequest) -> tuple[RefetchRequest, _Fetch]:
        node = self._nodes.get(request.node_id)
        if node is None or node.node_id != request.node_id or node.kind not in _REFETCH_KINDS:
            raise ValueError("Node is not authorized to refetch")
        routes = {
            (need.data_surface, need.tool_name) for need in node.data_requirements
            if need.need_id == request.need_id and need.port == request.port
        }
        if not request.port or not any(port.name == request.port for port in node.inputs) or len(routes) != 1:
            raise ValueError("Need is not authorized at this input port or its route is ambiguous")
        if not isinstance(request.selector, RefetchSelector):
            raise ValueError("Invalid refetch selector")
        selector = _normalize_selector(request.selector, self._as_of)
        if len(selector.subjects) > self._limits.max_subjects:
            raise ValueError("Selector exceeds the subject limit")
        if selector.limit > self._limits.max_records:
            raise ValueError("Selector exceeds the record limit")
        surface, route_tool = next(iter(routes))
        tools = tuple(sorted(self._effective_domain(node.node_id)))
        if route_tool is not None and route_tool not in tools:
            raise ValueError("Need's fetch tool is disabled for this node")
        normalized = asdict(selector)
        for name in ("as_of", "start", "end"):
            if normalized[name] is not None:
                normalized[name] = normalized[name].isoformat()
        material = json.dumps([surface, normalized, tools, self._as_of.isoformat()], sort_keys=True)
        fetch = _Fetch(sha256(material.encode("utf-8")).hexdigest(), surface, tools)
        return replace(request, selector=selector), fetch

    def _start(self, request: RefetchRequest, fetch: _Fetch) -> None:
        try:
            Thread(target=self._execute, args=(request, fetch), daemon=True).start()
        except RuntimeError:
            self._complete(fetch, reason="Could not start the refetch worker")

    def _execute(self, request: RefetchRequest, fetch: _Fetch) -> None:
        timeout = self._limits.fetch_timeout
        timer = Timer(timeout, self._complete, args=(fetch,), kwargs={"reason": _TIMEOUT_REASON})
        timer.daemon = True
        deadline = monotonic() + timeout
        try:
            timer.start()
        except RuntimeError:
            self._complete(fetch, reason="Could not start the refetch deadline timer")
            return

        records = ()
        reason = None
        try:
            records = self._fetcher(request, frozenset(fetch.tools))
        except Exception as exc:
            reason = f"Refetch fetcher raised {redact_text(type(exc).__name__)}"
        finally:
            finished_at = monotonic()
            timer.cancel()
        if finished_at >= deadline:
            self._complete(fetch, reason=_TIMEOUT_REASON, late=True)
            return
        if reason is None and (not isinstance(records, tuple) or len(records) > request.selector.limit):
            reason = "Fetcher returned an invalid batch or exceeded the requested record limit"
            records = ()
        if reason is None and records and all(
            isinstance(record, EvidenceRecord) and record.kind is EvidenceKind.FAILURE for record in records
        ):
            reason = redact_text("; ".join(dict.fromkeys(_failure_reason(record.value) for record in records)))
        self._complete(fetch, records=records, reason=reason)

    def _complete(
        self,
        fetch: _Fetch,
        *,
        records: tuple[EvidenceRecord, ...] = (),
        reason: str | None = None,
        late: bool = False,
    ) -> None:
        with self._changed:
            pending = any(
                entry.fetch == fetch and entry.ticket.status == "pending" for entry in self._submissions.values()
            )
            if late or (not pending and reason != _TIMEOUT_REASON):
                _LOGGER.warning("Ignored late refetch completion for %s", fetch.fetch_id)
            if not pending or fetch.fetch_id in self._publication_errors:
                return
            if reason is None and self._tool_domain is not None and not any(
                entry.fetch == fetch and self._effective_domain(entry.ticket.node_id) == frozenset(fetch.tools)
                for entry in self._submissions.values()
            ):
                reason = "Refetch tool domain was revoked"
            try:
                self._publish(fetch, records=records, reason=reason)
            except (OSError, ValueError) as exc:
                self._publication_errors[fetch.fetch_id] = exc
                _LOGGER.error("Could not publish refetch %s", fetch.fetch_id)
            else:
                try:
                    self._save(self._submissions, self._counts)
                except OSError:
                    # The ledger commit is authoritative until refetch.json catches up.
                    _LOGGER.error("Could not persist committed refetch %s", fetch.fetch_id)
            finally:
                self._changed.notify_all()

    def _publish(
        self,
        fetch: _Fetch,
        *,
        records: tuple[EvidenceRecord, ...] = (),
        reason: str | None = None,
    ) -> None:
        domain = frozenset(fetch.tools)
        consumers = frozenset(
            node_id for node_id, node in self._nodes.items()
            if node.kind in _REFETCH_KINDS and self._effective_domain(node_id) == domain
            and any(need.port is not None and need.data_surface == fetch.surface for need in node.data_requirements)
        )
        if reason is None:
            try:
                readers = consumers if self._report_node_id is None else consumers | {self._report_node_id}
                records = tuple(self._scope_record(record, readers) for record in records)
                result = self._ledger._publish_refetch(records, fetch_id=fetch.fetch_id, reason=None)
            except (TypeError, ValueError):
                reason = "Fetcher returned evidence that failed ledger validation"
        if reason is not None:
            record = EvidenceRecord(
                evidence_id=f"refetch-failure:{fetch.fetch_id}", kind=EvidenceKind.FAILURE,
                subject=fetch.surface, source="desk.refetch", locator=f"refetch:{fetch.fetch_id}",
                value={"reason": reason}, retrieved_at=datetime.now(timezone.utc), content_hash="", visibility=consumers,
            )
            record = replace(record, content_hash=evidence_content_hash(record))
            failures = tuple(
                self._scope_record(item, consumers | ({self._report_node_id} if self._report_node_id else set()))
                for item in records if isinstance(item, EvidenceRecord) and item.kind is EvidenceKind.FAILURE
                and item.content_hash == evidence_content_hash(item)
            )
            result = self._ledger._publish_refetch((*failures, record), fetch_id=fetch.fetch_id, reason=reason)

        snapshot_id, reason = result
        for ticket_id, entry in self._submissions.items():
            if entry.fetch == fetch:
                ticket = replace(
                    entry.ticket, status="done" if reason is None else "failed", snapshot_id=snapshot_id, reason=reason,
                )
                self._submissions[ticket_id] = replace(entry, ticket=ticket)

    @staticmethod
    def _scope_record(record: EvidenceRecord, consumers: frozenset[str]) -> EvidenceRecord:
        if not isinstance(record, EvidenceRecord) or evidence_content_hash(record) != record.content_hash:
            raise ValueError("Fetcher returned an invalid evidence record")
        visibility = record.visibility & consumers
        if visibility == record.visibility:
            return record
        scoped = replace(record, visibility=visibility)
        return replace(scoped, content_hash=evidence_content_hash(scoped))

    def _load(self) -> tuple[dict[str, _Submission], dict[str, int]]:
        try:
            encoded = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}, {}
        try:
            raw = json.loads(encoded)
            if raw["as_of"] != self._as_of.isoformat():
                raise ValueError("Run cutoff does not match stored refetch state")
            submissions = {}
            counts = Counter()
            keys = set()
            for item in raw["submissions"]:
                ticket = RefetchTicket(**item["ticket"])
                key = (ticket.node_id, ticket.need_id)
                if ticket.ticket_id in submissions or (ticket.status != "refused" and key in keys):
                    raise ValueError("Duplicate refetch ticket")
                if ticket.status != "refused":
                    keys.add(key)
                metadata = item["fetch"]
                fetch = _Fetch(metadata["fetch_id"], metadata["surface"], tuple(metadata["tools"])) if metadata else None
                if (fetch is None) != (ticket.status == "refused"):
                    raise ValueError("Refetch ticket and admission metadata disagree")
                if fetch is not None:
                    counts[ticket.node_id] += 1
                submissions[ticket.ticket_id] = _Submission(ticket, fetch, item.get("port"))
            if counts != raw["counts"]:
                raise ValueError("Stored refetch counts do not match admitted tickets")
            return submissions, dict(counts)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid refetch state: {exc}") from exc

    def _save(self, submissions: dict[str, _Submission], counts: dict[str, int]) -> None:
        _atomic_write_json(self._path, {
            "as_of": self._as_of.isoformat(),
            "submissions": [asdict(entry) for entry in submissions.values()],
            "counts": counts,
        })
