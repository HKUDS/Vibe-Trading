"""File-backed publication and projection of Desk evidence snapshots."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import fields, replace
from datetime import datetime, timezone
from hashlib import sha256
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Protocol

from src.tools.redaction import RESULT_SINK, redact_payload, redact_text

from .contracts import ArtifactRef, EvidenceKind, EvidenceProjection, EvidenceRecord, RefetchRequest, Snapshot


_ROW_TIMES = frozenset({
    "date", "trade_date", "datetime", "timestamp", "report_date", "period_end", "as_of",
    "observed_at", "available_at", "published", "published_at", "publication_date",
    "filing_date", "accepted_at", "release_date", "revised_at", "first_time", "last_time",
})
_UNAVAILABLE = object()


def _row_at_cutoff(value: object, cutoff: datetime) -> object:
    """Apply observation and publication dates before exposing any panel values."""
    if isinstance(value, Mapping):
        for key, stamp in value.items():
            if key.casefold() not in _ROW_TIMES or stamp is None:
                continue
            try:
                instant = datetime.fromisoformat(stamp)
            except (TypeError, ValueError):
                return _UNAVAILABLE
            if (instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)) > cutoff:
                return _UNAVAILABLE
        children = {key: _row_at_cutoff(item, cutoff) for key, item in value.items()}
        if children == value:
            return value
        # Aggregates and delivery summaries for the original untrimmed panel
        # are not valid evidence over the retained subset.
        metadata = {
            "_summary", "_coverage", "_data_layout", "_request_window", "summary", "statistics", "coverage",
            "paging", "_paging", "pagination",
        }
        children = {key: item for key, item in children.items() if item is not _UNAVAILABLE and key not in metadata}
        if any(key in value and key not in children for key in ("data", "rows", "series", "periods", "filings", "articles")):
            return _UNAVAILABLE
        if not any(key for key in children if not key.startswith("_") and isinstance(children[key], (Mapping, tuple, list))):
            return _UNAVAILABLE
        return children
    if isinstance(value, (tuple, list)):
        dated = any(isinstance(row, Mapping) and _ROW_TIMES.intersection(key.casefold() for key in row) for row in value)
        rows = tuple(
            clipped for row in value
            if (not dated or isinstance(row, Mapping) and any(
                key.casefold() in _ROW_TIMES and stamp is not None for key, stamp in row.items()
            )) and (clipped := _row_at_cutoff(row, cutoff)) is not _UNAVAILABLE
        )
        if len(rows) == len(value) and all(left is right for left, right in zip(rows, value)):
            return value
        return rows if rows else _UNAVAILABLE
    return value


def _trim_record(record: EvidenceRecord, cutoff: datetime) -> EvidenceRecord | None:
    value = _row_at_cutoff(record.value, cutoff)
    if value is _UNAVAILABLE:
        return None
    if value == record.value:
        return record
    clipped = replace(record, value=value)
    return replace(clipped, content_hash=evidence_content_hash(clipped))


class _RefetchSubmitter(Protocol):
    def submit(self, request: RefetchRequest) -> object: ...


def _json_value(value: object) -> object:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, ArtifactRef):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    raise TypeError(f"Cannot encode ledger value of type {type(value).__name__}")


def _digest(value: object) -> str:
    encoded = json.dumps(
        value, default=_json_value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return sha256(encoded.encode("utf-8")).hexdigest()


def _record_payload(record: EvidenceRecord) -> dict:
    return {field.name: getattr(record, field.name) for field in fields(record) if field.name != "content_hash"}


def evidence_content_hash(record: EvidenceRecord) -> str:
    """Compute the SHA-256 digest of the canonical evidence record.

    Args:
        record: Evidence with any placeholder in its content_hash field.

    Returns:
        Hex digest covering the payload, provenance and visibility.
    """
    return _digest(_record_payload(record))


def _computation_binding(record: EvidenceRecord, snapshot_id: str) -> dict:
    return {
        "id": record.evidence_id,
        "snapshot_id": snapshot_id,
        "parents": sorted(record.parent_evidence_ids),
        "metrics_hash": _digest(record.value),
        "scenario": not record.parent_evidence_ids,
    }


def _decode_record(raw: dict) -> EvidenceRecord:
    values = dict(raw)
    content_hash = values.pop("content_hash")
    if content_hash != _digest(values):
        raise ValueError(f"Evidence content hash mismatch for {values.get('evidence_id')!r}")

    for name in ("retrieved_at", "observed_at", "available_at"):
        if values.get(name) is not None:
            values[name] = datetime.fromisoformat(values[name])
    if values.get("execution_receipt") is not None:
        values["execution_receipt"] = ArtifactRef(**values["execution_receipt"])
    return EvidenceRecord(content_hash=content_hash, **values)


def _atomic_write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp", delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, default=_json_value, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class FileEvidenceLedger:
    """Persist a run's immutable snapshot chain under one controller's ownership.

    Readers open the complete history image on each call. One ledger instance
    owns writes for the directory at a time and serializes its publish calls.

    Args:
        run_dir: Directory reserved for this run's ledger.
        as_of: Fixed, timezone-aware cutoff for the run.
        node_grants: Controller's current node authorization map. Missing nodes
            are unknown and nodes mapped to False are denied.
        refetch_controller: Optional controller that accepts refetch submissions.
        enforce_row_cutoff: Apply the cutoff to dates inside observation payloads.

    Raises:
        ValueError: If the cutoff lacks a time zone.
    """

    def __init__(
        self,
        run_dir: Path,
        *,
        as_of: datetime,
        node_grants: Mapping[str, bool],
        refetch_controller: _RefetchSubmitter | None = None,
        enforce_row_cutoff: bool = True,
    ) -> None:
        if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
            raise ValueError("as_of must be a timezone-aware datetime")
        self._path = run_dir / "ledger.json"
        excluded = run_dir / "excluded.json"
        self.excluded = frozenset(json.loads(excluded.read_text(encoding="utf-8"))) if excluded.is_file() else frozenset()
        self._as_of = as_of.astimezone(timezone.utc)
        self._node_grants = node_grants
        self._refetch_controller = refetch_controller
        self._enforce_row_cutoff = enforce_row_cutoff
        self._publish_lock = Lock()

    @property
    def run_dir(self) -> Path:
        """Return the directory containing this run's ledger files.

        Returns:
            The path supplied when the ledger was created.
        """
        return self._path.parent

    @property
    def as_of(self) -> datetime:
        """Return the UTC cutoff of the run.

        Returns:
            The normalized, timezone-aware ledger cutoff.
        """
        return self._as_of

    def bind_refetch_controller(self, controller: _RefetchSubmitter) -> None:
        """Connect a controller constructed with this ledger before using it.

        Args:
            controller: The controller accepting this run's refetch submissions.

        Raises:
            ValueError: If a different controller has already been bound.
        """
        if self._refetch_controller is not None and self._refetch_controller is not controller:
            raise ValueError("A refetch controller is already bound to this ledger")
        self._refetch_controller = controller

    def submit_refetch(self, request: RefetchRequest) -> None:
        """Delegate a refetch request through the ledger protocol.

        Args:
            request: A node's request for evidence at a declared input port.

        Raises:
            NotImplementedError: If the ledger has no bound refetch controller.
            OSError: If the controller cannot persist the submission.
        """
        if self._refetch_controller is None:
            raise NotImplementedError("FileEvidenceLedger refetch requires a bound controller")
        self._refetch_controller.submit(request)

    def _load(self) -> tuple[list[dict], dict[str, EvidenceRecord]]:
        try:
            encoded = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return [], {}

        records: dict[str, EvidenceRecord] = {}
        parent_id = None
        try:
            state = json.loads(encoded)
            if state["as_of"] != self._as_of.isoformat():
                raise ValueError("Run cutoff does not match the stored ledger")
            entries = state["snapshots"]
            if not isinstance(entries, list) or not entries:
                raise ValueError("Ledger history must contain a published snapshot")
            for version, entry in enumerate(entries, 1):
                if type(entry["version"]) is not int or entry["version"] != version:
                    raise ValueError("Invalid ledger snapshot version")
                if entry["parent_snapshot_id"] != parent_id:
                    raise ValueError("Invalid ledger snapshot parent")
                for raw in entry["records"]:
                    record = _decode_record(raw)
                    evidence_id = record.evidence_id
                    if not isinstance(evidence_id, str) or not evidence_id or evidence_id in records:
                        raise ValueError(f"Invalid or duplicate ledger evidence ID {record.evidence_id!r}")
                    records[evidence_id] = record
                snapshot_id = entry["snapshot_id"]
                if snapshot_id != _digest({key: value for key, value in entry.items() if key != "snapshot_id"}):
                    raise ValueError("Ledger snapshot hash mismatch")
                parent_id = snapshot_id
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid ledger history: {exc}") from exc
        return entries, records

    def _write(self, entries: list[dict]) -> None:
        _atomic_write_json(self._path, {"as_of": self._as_of, "snapshots": entries})

    def publish(self, records: tuple[EvidenceRecord, ...], *, parent_snapshot_id: str | None) -> Snapshot:
        """Validate and atomically append one immutable snapshot.

        Args:
            records: New evidence sealed with evidence_content_hash.
            parent_snapshot_id: Expected head, or None for the first publication.

        Returns:
            The committed snapshot and its cumulative evidence membership.

        Raises:
            ValueError: If the parent is stale, the ledger is corrupt, or a record
                is invalid, duplicates an ID, or fails its hash check.
            OSError: If reading or publishing the history image fails.
        """
        with self._publish_lock:
            entries, existing = self._load()
            head = entries[-1]["snapshot_id"] if entries else None
            if parent_snapshot_id != head:
                raise ValueError("Expected parent is not the current ledger head")

            return self._append(entries, existing, records)

    def _publish_computation(self, record: EvidenceRecord) -> Snapshot:
        with self._publish_lock:
            entries, existing = self._load()
            if not self._verified_computation(entries, existing, record, len(entries) + 1):
                raise ValueError("Desk computation receipt or pinned inputs could not be verified")
            return self._append(entries, existing, (record,))

    def _publish_refetch(
        self, records: tuple[EvidenceRecord, ...], *, fetch_id: str, reason: str | None,
    ) -> tuple[str, str | None]:
        # The marker is part of the hashed snapshot. A reopened controller can
        # resolve an interrupted ticket write even if other snapshots followed.
        with self._publish_lock:
            entries, existing = self._load()
            for entry in reversed(entries):
                marker = entry.get("refetch")
                if marker is not None and marker["fetch_id"] == fetch_id:
                    return entry["snapshot_id"], marker["reason"]
            snapshot = self._append(entries, existing, records, refetch={"fetch_id": fetch_id, "reason": reason})
            return snapshot.snapshot_id, reason

    def _append(
        self,
        entries: list[dict],
        existing: Mapping[str, EvidenceRecord],
        records: tuple[EvidenceRecord, ...],
        *,
        refetch: dict[str, str | None] | None = None,
        citations: dict | None = None,
    ) -> Snapshot:
        batch: dict[str, dict] = {}
        for record in records:
            if not isinstance(record, EvidenceRecord) or not isinstance(record.evidence_id, str):
                raise ValueError("Evidence requires a string ID")
            evidence_id = record.evidence_id
            if not evidence_id or evidence_id in existing or evidence_id in batch:
                raise ValueError(f"Invalid or duplicate ledger evidence ID {evidence_id!r}")
            payload = json.loads(json.dumps(_record_payload(record), default=_json_value))
            if record.content_hash != _digest(payload):
                raise ValueError(f"Evidence content hash mismatch for {evidence_id!r}")
            # Check the supplied seal before normalizing the persisted record.
            safe = redact_payload(payload, sink=RESULT_SINK)
            # IDs are graph links. A rewrite would break pinned references.
            for key in ("evidence_id", "visibility", "parent_evidence_ids", "execution_receipt"):
                if safe[key] != payload[key]:
                    raise ValueError("Evidence contains an unsafe reference")
            batch[evidence_id] = {**safe, "content_hash": _digest(safe)}

        entry = {
            "version": len(entries) + 1,
            "parent_snapshot_id": entries[-1]["snapshot_id"] if entries else None,
            "records": [batch[evidence_id] for evidence_id in sorted(batch)],
        }
        if refetch is not None:
            entry["refetch"] = refetch
        if citations is not None:
            entry["citations"] = citations
        snapshot_id = _digest(entry)
        snapshot = Snapshot(
            snapshot_id=snapshot_id, version=entry["version"], evidence_ids=frozenset(existing.keys() | batch.keys()),
            parent_snapshot_id=entry["parent_snapshot_id"],
        )
        self._write([*entries, {**entry, "snapshot_id": snapshot_id}])
        return snapshot

    def _grant_citations(self, ref: ArtifactRef, evidence_ids: tuple[str, ...], *, node_id: str) -> Snapshot:
        # Bindings supply only sealed artifacts. Check the producer at the
        # artifact's original snapshot, including grants available at that time.
        if ref.snapshot_id is None or self._node_grants.get(node_id) is not True:
            raise PermissionError("Citation transfer is unavailable")
        with self._publish_lock:
            entries, records = self._load()
            producer = self._project(entries, records, ref.snapshot_id, node_id=ref.node_id)
            if not {record.evidence_id for record in producer.records}.issuperset(evidence_ids):
                raise PermissionError("Artifact cites evidence outside the producer's projection")
            head = entries[-1]["snapshot_id"]
            if not evidence_ids:
                return self._lookup_snapshot(entries, head)
            source = f"cited_by:{ref.node_id}.{ref.port}"
            if redact_text(source) != source:
                raise ValueError("Citation source contains an unsafe reference")
            grant = {
                "source": source, "node_id": node_id, "producer_snapshot_id": ref.snapshot_id,
                "artifact_hash": ref.content_hash, "evidence_ids": sorted(set(evidence_ids)),
            }
            if any(entry.get("citations") == grant for entry in entries):
                return self._lookup_snapshot(entries, head)
            return self._append(entries, records, (), citations=grant)

    def get_snapshot(self, snapshot_id: str | None = None) -> Snapshot:
        """Read a snapshot from verified, committed history.

        Args:
            snapshot_id: Pinned version, or None for the current head.

        Returns:
            The requested snapshot.

        Raises:
            LookupError: If no published snapshot matches.
            ValueError: If the stored ledger fails verification.
        """
        entries, _ = self._load()
        if snapshot_id is None and entries:
            snapshot_id = entries[-1]["snapshot_id"]
        return self._lookup_snapshot(entries, snapshot_id)

    @staticmethod
    def _lookup_snapshot(entries: list[dict], snapshot_id: str | None) -> Snapshot:
        for entry in entries:
            if entry["snapshot_id"] == snapshot_id:
                version = entry["version"]
                return Snapshot(
                    snapshot_id=entry["snapshot_id"], version=version, parent_snapshot_id=entry["parent_snapshot_id"],
                    evidence_ids=frozenset(
                        raw["evidence_id"] for previous in islice(entries, version) for raw in previous["records"]
                    ),
                )
        raise LookupError(f"Unknown ledger snapshot: {snapshot_id!r}")

    def _snapshot_delta(self, snapshot_id: str) -> frozenset[str]:
        entries, _ = self._load()
        snapshot = self._lookup_snapshot(entries, snapshot_id)
        return frozenset(raw["evidence_id"] for raw in entries[snapshot.version - 1]["records"])

    def project(self, snapshot_id: str, *, node_id: str) -> EvidenceProjection:
        """Read the node's authorized evidence at a pinned snapshot and cutoff.

        Args:
            snapshot_id: Published version to project.
            node_id: Consumer ID from the controller's current grants.

        Returns:
            Immutable records and a digest of their ordered content at the cutoff.

        Raises:
            LookupError: If the snapshot or node is unknown.
            PermissionError: If the node's current grant denies access.
            ValueError: If the stored ledger fails verification.
        """
        entries, evidence = self._load()
        return self._project(entries, evidence, snapshot_id, node_id=node_id)

    def _project(
        self, entries: list[dict], evidence: dict[str, EvidenceRecord], snapshot_id: str,
        *, node_id: str, authorize: bool = True, only: frozenset[str] | None = None,
    ) -> EvidenceProjection:
        if authorize:
            try:
                granted = self._node_grants[node_id]
            except KeyError as exc:
                raise LookupError(f"Unknown ledger consumer: {node_id!r}") from exc
            if granted is not True:
                raise PermissionError(f"Ledger projection denied for {node_id!r}")

        snapshot = self._lookup_snapshot(entries, snapshot_id)
        cited = {
            evidence_id
            for entry in islice(entries, snapshot.version)
            if (grant := entry.get("citations")) is not None and grant["node_id"] == node_id
            for evidence_id in grant["evidence_ids"]
        }
        visible: dict[str, bool] = {}
        projected: dict[str, EvidenceRecord] = {}

        def can_read(evidence_id: str) -> bool:
            if evidence_id not in snapshot.evidence_ids or evidence_id in self.excluded:
                return False
            if evidence_id in visible:
                return visible[evidence_id]
            record = evidence[evidence_id]
            # A cyclic dependency cannot establish the availability of any input.
            visible[evidence_id] = False
            if evidence_id not in cited and node_id not in record.visibility:
                return False
            if self._enforce_row_cutoff and record.kind is EvidenceKind.OBSERVATION:
                record = _trim_record(record, self._as_of)
                if record is None:
                    return False
            projected[evidence_id] = record
            if evidence_id in cited:
                # The producer already passed cutoff and input checks. Its
                # cited computation can transfer without exposing its inputs.
                visible[evidence_id] = (
                    record.kind is not EvidenceKind.COMPUTATION
                    or self._verified_computation(entries, evidence, record, snapshot.version)
                )
            elif record.kind is EvidenceKind.COMPUTATION:
                visible[evidence_id] = self._verified_computation(entries, evidence, record, snapshot.version) and all(
                    can_read(parent) and evidence[parent].kind is not EvidenceKind.FAILURE for parent in record.parent_evidence_ids
                )
            else:
                visible[evidence_id] = self._visible_at_cutoff(record)
            return visible[evidence_id]

        records = [projected[key] for key in sorted(snapshot.evidence_ids if only is None else only) if can_read(key)]
        return EvidenceProjection(
            snapshot_id=snapshot.snapshot_id, version=snapshot.version, as_of=self._as_of, records=tuple(records),
            projection_hash=_digest({"as_of": self._as_of, "records": [record.content_hash for record in records]}),
        )

    def _verified_computation(
        self, entries: list[dict], evidence: dict[str, EvidenceRecord], record: EvidenceRecord, version: int,
    ) -> bool:
        receipt = record.execution_receipt
        if (
            receipt is None or receipt.schema != "compute_receipt/v1" or receipt.locator != record.locator
            or receipt.node_id != record.subject
            or not self._visible_at_cutoff(record)
        ):
            return False
        try:
            pinned = self._lookup_snapshot(entries, receipt.snapshot_id)
            if pinned.version >= version or not record.parent_evidence_ids <= pinned.evidence_ids:
                return False
            root = self.run_dir.parent.resolve()
            path = (root / receipt.locator).resolve()
            if not path.is_relative_to(root / "nodes" / receipt.node_id / "compute" / "receipts") or path.name != "receipt.json":
                return False
            content = path.read_bytes()
            if sha256(content).hexdigest() != receipt.content_hash:
                return False
            manifest = json.loads(content)
            if (
                manifest["tool"] != record.source or manifest["status"] != "ok"
                or manifest["evidence"] != _computation_binding(record, receipt.snapshot_id)
            ):
                return False
            for filename, digest in manifest["outputs"].items():
                output = (path.parent / filename).resolve()
                if not output.is_relative_to(path.parent) or sha256(output.read_bytes()).hexdigest() != digest:
                    return False
            if not record.parent_evidence_ids:
                return record.source == "quantlib_call"
            producer = self._project(
                entries, evidence, pinned.snapshot_id, node_id=receipt.node_id, authorize=False,
                only=record.parent_evidence_ids,
            )
            return record.parent_evidence_ids <= {
                parent.evidence_id for parent in producer.records if parent.kind is not EvidenceKind.FAILURE
            }
        except (KeyError, LookupError, OSError, PermissionError, TypeError, ValueError):
            return False

    def _visible_at_cutoff(self, record: EvidenceRecord) -> bool:
        if record.observed_at is not None and record.observed_at > self._as_of:
            return False
        if record.available_at is None:
            return record.kind is EvidenceKind.FAILURE
        return record.available_at <= self._as_of
