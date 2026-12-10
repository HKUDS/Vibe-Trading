"""File-backed publication and projection of Desk evidence snapshots."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import fields
from datetime import datetime, timezone
from hashlib import sha256
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from .contracts import ArtifactRef, EvidenceKind, EvidenceProjection, EvidenceRecord, Snapshot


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


class FileEvidenceLedger:
    """Persist a run's immutable snapshot chain under one controller's ownership.

    Readers open the complete history image on each call. One ledger instance
    owns writes for the directory at a time and serializes its publish calls.

    Args:
        run_dir: Directory reserved for this run's ledger.
        as_of: Fixed, timezone-aware cutoff for the run.
        node_grants: Controller's current node authorization map. Missing nodes
            are unknown and nodes mapped to False are denied.

    Raises:
        ValueError: If the cutoff lacks a time zone.
    """

    def __init__(self, run_dir: Path, *, as_of: datetime, node_grants: Mapping[str, bool]) -> None:
        if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
            raise ValueError("as_of must be a timezone-aware datetime")
        self._path = run_dir / "ledger.json"
        self._as_of = as_of.astimezone(timezone.utc)
        self._node_grants = node_grants
        self._publish_lock = Lock()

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
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self._path.parent, prefix=".ledger-", suffix=".tmp", delete=False,
            ) as handle:
                temporary = Path(handle.name)
                json.dump({"as_of": self._as_of, "snapshots": entries}, handle, default=_json_value, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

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

            batch: dict[str, dict] = {}
            for record in records:
                if not isinstance(record, EvidenceRecord) or not isinstance(record.evidence_id, str):
                    raise ValueError("Evidence requires a string ID")
                evidence_id = record.evidence_id
                if not evidence_id or evidence_id in existing or evidence_id in batch:
                    raise ValueError(f"Invalid or duplicate ledger evidence ID {evidence_id!r}")
                payload = _record_payload(record)
                if record.content_hash != _digest(payload):
                    raise ValueError(f"Evidence content hash mismatch for {evidence_id!r}")
                batch[evidence_id] = {**payload, "content_hash": record.content_hash}

            entry = {
                "version": len(entries) + 1,
                "parent_snapshot_id": head,
                "records": [batch[evidence_id] for evidence_id in sorted(batch)],
            }
            snapshot_id = _digest(entry)
            snapshot = Snapshot(
                snapshot_id=snapshot_id, version=entry["version"], evidence_ids=frozenset(existing.keys() | batch.keys()),
                parent_snapshot_id=head,
            )
            self._write([*entries, {**entry, "snapshot_id": snapshot_id}])
            return snapshot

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
        try:
            granted = self._node_grants[node_id]
        except KeyError as exc:
            raise LookupError(f"Unknown ledger consumer: {node_id!r}") from exc
        if granted is not True:
            raise PermissionError(f"Ledger projection denied for {node_id!r}")

        entries, evidence = self._load()
        snapshot = self._lookup_snapshot(entries, snapshot_id)
        records = []
        for evidence_id in sorted(snapshot.evidence_ids):
            record = evidence[evidence_id]
            if node_id in record.visibility and self._visible_at_cutoff(record):
                records.append(record)
        return EvidenceProjection(
            snapshot_id=snapshot.snapshot_id, version=snapshot.version, as_of=self._as_of, records=tuple(records),
            projection_hash=_digest({"as_of": self._as_of, "records": [record.content_hash for record in records]}),
        )

    def _visible_at_cutoff(self, record: EvidenceRecord) -> bool:
        if record.observed_at is not None and record.observed_at > self._as_of:
            return False
        if record.available_at is None:
            return record.kind is EvidenceKind.FAILURE
        return record.available_at <= self._as_of
