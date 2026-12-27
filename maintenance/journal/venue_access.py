"""One owner-provisioned read capability per local, synthetic venue snapshot."""

from datetime import datetime, timezone
from pathlib import Path
import secrets

from .exception_cases import _read
from .portfolio_limits import _utc
from .replay_thesis_evidence import _read_object
from .review_bundle import _publish_new_file
from .strategy_card import digest, encode
from .venue_adapters import PROFILES

RESOURCES = ("trades", "events", "assets")
READ = "read_events"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def provision(root: Path, snapshots, *, starts, expires):
    """Owner operation. Pin the supplied bytes in a new private directory."""
    if _utc(starts) >= _utc(expires) or not snapshots or not snapshots.keys() <= PROFILES.keys():
        raise ValueError("invalid grant")
    if any(set(data) != set(RESOURCES) for data in snapshots.values()):
        raise ValueError("expected three bound resources")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    token = secrets.token_hex(32).encode()
    hashes = {}
    for venue, files in snapshots.items():
        hashes[venue] = {}
        for resource, raw in files.items():
            _publish_new_file(root / venue / (resource + ".csv"), raw)
            hashes[venue][resource] = digest(raw)
    grant = dict(
        schema="journal.venue-grant.v1",
        action=READ,
        account="demo",
        month="2026-01",
        starts=starts,
        expires=expires,
        files=hashes,
        key_sha256=digest(token),
    )
    _publish_new_file(root / "grant.json", encode(grant))
    _publish_new_file(root / "reader.key", token)


def revoke(root):
    _publish_new_file(root / "revoked", b"revoked\n")


def _authorize(root, key, *, venues, account, month, action, as_of, at):
    """Check the whole request before opening any input CSV. Access time is not caller-supplied."""
    grant = _read_object(_read(root / "grant.json"), "grant")
    if not secrets.compare_digest(grant["key_sha256"], digest(key)):
        raise PermissionError("invalid_key")
    if (root / "revoked").exists():
        raise PermissionError("revoked")
    if not _utc(grant["starts"]) <= _utc(at) < _utc(grant["expires"]):
        raise PermissionError("inactive")
    if grant["schema"] != "journal.venue-grant.v1" or grant["action"] != READ or action != READ:
        raise PermissionError("action_denied")
    if account != grant["account"] or month != grant["month"]:
        raise PermissionError("scope_denied")
    if (
        not venues
        or len(set(venues)) != len(venues)
        or any(v not in PROFILES or v not in grant["files"] for v in venues)
    ):
        raise PermissionError("venue_denied")
    if _utc(as_of) > _utc(at):
        raise PermissionError("future_cutoff")
    scope = dict(
        action=READ,
        account=account,
        month=month,
        venues=list(venues),
        accessed_at=at,
        starts=grant["starts"],
        expires=grant["expires"],
        as_of=as_of,
    )
    return scope, {v: grant["files"][v] for v in venues}


def load(root, venue, expected):
    result = {}
    for resource in RESOURCES:
        file = root / venue / (resource + ".csv")
        if file.is_symlink() or file.parent.is_symlink():
            raise PermissionError("unbound_source")
        raw = _read(file)
        if digest(raw) != expected[resource]:
            raise PermissionError("changed_source")
        result[resource] = raw
    return result
