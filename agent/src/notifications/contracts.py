"""Tiny source-side event journal, shared by independent SQLite owners."""

from __future__ import annotations

import hashlib
import json
import time

JOURNAL = """
CREATE TABLE IF NOT EXISTS notification_events(
 id TEXT PRIMARY KEY, source TEXT NOT NULL, resource TEXT NOT NULL, kind TEXT NOT NULL,
 occurred REAL NOT NULL, detail TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS pending_notifications ON notification_events(occurred) WHERE processed=0;
"""

SCHEMA = (
    JOURNAL
    + """
CREATE TABLE IF NOT EXISTS notification_rules(
 scope TEXT PRIMARY KEY, spec TEXT NOT NULL, since REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notification_deliveries(
 id TEXT PRIMARY KEY, event TEXT NOT NULL, ref TEXT NOT NULL, channel TEXT NOT NULL,
 binding TEXT NOT NULL, scope TEXT NOT NULL, revision REAL NOT NULL,
 state TEXT NOT NULL, due REAL NOT NULL, updated REAL NOT NULL, digest TEXT,
 batch TEXT, lease TEXT, expires REAL, attempts INTEGER DEFAULT 0, error TEXT,
 provider_id TEXT, confirmed INTEGER DEFAULT 0, UNIQUE(event,binding));
CREATE INDEX IF NOT EXISTS notification_due ON notification_deliveries(state,due);
CREATE INDEX IF NOT EXISTS notification_batch ON notification_deliveries(batch);
CREATE INDEX IF NOT EXISTS notification_history ON notification_events(occurred DESC);
"""
)


def identity(*fields: str) -> str:
    """Derive a stable private identity.

    Args:
        fields: Unambiguous source attributes.

    Returns:
        A digest safe for use as a primary key.
    """
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def record(db, source, resource, version, kind, *, at=None, **detail):
    """Append one transition inside its owner's write transaction.

    Args:
        db: Source SQLite connection.
        source: Trusted domain name.
        resource: Local resource identity.
        version: Stable invocation, business day or incident identity.
        kind: Owner-adjudicated outcome.
        at: Original commit time for file-backed results.
        detail: Only structured references and safe status fields.

    Returns:
        Stable identifier, including on replay.
    """
    event = identity(source, resource, str(version), kind)
    db.execute(
        """INSERT INTO notification_events(id,source,resource,kind,occurred,detail)
           VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        (event, source, resource, kind, time.time() if at is None else at, json.dumps(detail, allow_nan=False)),
    )
    return event
