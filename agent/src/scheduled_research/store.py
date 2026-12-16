"""SQLite job rows for production. Explicit JSON paths support legacy import and export.

Only the API lifespan owns research dispatch. Standalone workers own tracking only.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.config.paths import get_runtime_root
from src.scheduled_research.models import DeliveryStatus, ScheduledResearchJob, validate_schedule, validate_timezone_shape

logger = logging.getLogger(__name__)

_STORE_FILENAME = "scheduled_research_jobs.json"
# Stays 1 across scheduler unification: the new job fields (``executor_kind``,
# ``internal_callable``) and ``source_type="system"`` are additive and this
# version's reader defaults them for old files. The documented flip side is
# fail-closed: pre-unification code rejects a ``source_type="system"`` row in
# ``from_dict`` and quarantines the WHOLE file as ``.corrupt-<ts>`` — so
# downgrading to a version before scheduler-unification requires removing
# system job rows first.
_SCHEMA_VERSION = 1


def _default_store_path() -> Path:
    """Return the default path for the scheduled-research store.

    Roots job state under the user runtime dir (``~/.vibe-trading`` by
    default), never inside the repo working tree — the same root the live
    runtime, swarm config, and persistent memory resolve via
    :func:`src.config.paths.get_runtime_root`.
    """
    return get_runtime_root() / "scheduled_research" / _STORE_FILENAME


class CorruptStoreError(RuntimeError):
    """Raised when the store exists but cannot be parsed.

    The corrupt file is renamed aside (quarantined) before this is raised.

    Attributes:
        original: Path that failed to parse.
        quarantined: Path the corrupt file was moved to.
        cause: Short description of the parse failure.
    """

    def __init__(self, original: Path, quarantined: Path, cause: str) -> None:
        super().__init__(f"scheduled-research store {original} is corrupt ({cause}); quarantined to {quarantined}")
        self.original = original
        self.quarantined = quarantined
        self.cause = cause


class LegacyImportError(RuntimeError):
    """The original job file needs repair before SQLite can take ownership."""


class ScheduledResearchJobStore:
    """Durable, crash-safe persistence for scheduled research jobs.

    The store is a thin envelope around a dict of
    :class:`~src.scheduled_research.models.ScheduledResearchJob` keyed by
    job id. It owns only serialization and atomic I/O; scheduling decisions
    live elsewhere.

    Attributes:
        path: SQLite file in production, or an explicitly selected JSON file.
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        """Initialize the store.

        Args:
            path: Explicit path. Defaults to
                ``<runtime root>/scheduled_research/scheduled_research_jobs.db``
                (see :func:`_default_store_path`).
        """
        self.sqlite = path is None
        self.path = path if path is not None else _default_store_path().with_suffix(".db")

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            # Delivery metadata has the same private permissions as the old JSON file.
            self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute("PRAGMA user_version").fetchone()[0]:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("PRAGMA user_version").fetchone()[0]:
                    db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, row TEXT NOT NULL)")
                    # A failed import must keep the source in place. Quarantining
                    # it would let the next startup accept an empty database.
                    source = self.path.with_suffix(".json")
                    try:
                        legacy = ScheduledResearchJobStore(source)._read_json()
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        raise LegacyImportError(
                            f"Cannot import scheduled research from {source}. "
                            "Repair or restore the JSON file and restart. "
                            "To start without scheduled research, set VIBE_TRADING_ENABLE_SCHEDULER=0."
                        ) from exc
                    for job in legacy.values():
                        if job.executor_kind == "prompt":
                            job.paused = True
                            # Resuming a schedule authorizes future runs only.
                            # A pre-upgrade send may already have reached its target.
                            if job.delivery.status in (DeliveryStatus.SENDING, DeliveryStatus.PENDING):
                                job.delivery.status = DeliveryStatus.FAILED
                                job.delivery.error = (
                                    "Delivery unconfirmed during upgrade. Check the previous session "
                                    "and destination before sending the briefing manually."
                                )
                        self._put(db, job)
                    db.execute("PRAGMA user_version=1")
                db.commit()
            yield db

    @staticmethod
    def _decode(raw: str) -> ScheduledResearchJob:
        job = ScheduledResearchJob.from_dict(json.loads(raw))
        # Transient compare-and-swap token. Never include it in the job schema
        # or compare reserialized JSON from a different application version.
        job._stored_row = raw
        return job

    def update_current(self, job: ScheduledResearchJob, *, validate: bool = True, notification=None) -> bool:
        """Update a loaded job only if another writer has not changed it.

        Args:
            job: Mutable snapshot returned by get or load.
            validate: Validate authored schedules. Lifecycle writes skip this.
            notification: Optional event committed with the winning row.

        Returns:
            False if the SQLite row was edited, replaced or deleted since the read.
            Explicit JSON files retain the original single-writer behavior.
        """
        if not self.sqlite:
            self.upsert(job, validate=validate)
            return True
        if validate:
            validate_schedule(job.schedule)
            validate_timezone_shape(job.timezone)
        raw = json.dumps(job.to_dict(), ensure_ascii=False)
        with self._connection() as db:
            changed = db.execute(
                "UPDATE jobs SET row=? WHERE id=? AND row=?",
                (raw, job.id, getattr(job, "_stored_row", None)),
            ).rowcount
            if changed and notification:
                from src.notifications.briefings import append
                from src.notifications.contracts import JOURNAL

                # executescript would implicitly commit the successful CAS.
                for statement in JOURNAL.split(";"):
                    if statement.strip():
                        db.execute(statement)
                append(db, job, notification)
        if changed:
            job._stored_row = raw
        return bool(changed)

    @staticmethod
    def _put(db, job):
        db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?)",
                   (job.id, json.dumps(job.to_dict(), ensure_ascii=False)))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def load(self) -> Dict[str, ScheduledResearchJob]:
        """Load all persisted jobs.

        Returns:
            A dict mapping job id to job. Empty when the store has never been
            written.

        Raises:
            CorruptStoreError: When an explicit JSON store cannot be parsed.
            LegacyImportError: When the first SQLite import cannot read the old store.
        """
        if self.sqlite:
            with self._connection() as db:
                return {key: self._decode(raw)
                        for key, raw in db.execute("SELECT id,row FROM jobs")}
        try:
            return self._read_json()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            quarantined = self._quarantine(str(exc))
            raise CorruptStoreError(self.path, quarantined, str(exc)) from exc

    def _read_json(self) -> Dict[str, ScheduledResearchJob]:
        """Read a legacy store without renaming or modifying the source."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        rows = self._extract_jobs(json.loads(raw))
        jobs = (ScheduledResearchJob.from_dict(item) for item in rows)
        return {job.id: job for job in jobs}

    def save(self, jobs: Dict[str, ScheduledResearchJob]) -> None:
        """Atomically persist the full job set.

        Write sequence: temp file in same dir -> fsync -> os.replace -> fsync
        parent dir. A SIGKILL at any step leaves either the old complete store
        or the new one, never a partial write.

        Args:
            jobs: Mapping of job id to job (the full set, not a delta).

        Raises:
            OSError: When the directory cannot be created or the write fails.
        """
        if self.sqlite:
            with self._connection() as db:
                db.execute("DELETE FROM jobs")
                for job in jobs.values():
                    self._put(db, job)
            return
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._envelope(jobs), ensure_ascii=False, indent=2)

        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)

        os.replace(tmp, target)
        self._fsync_dir(target.parent)

    def upsert(self, job: ScheduledResearchJob, *, validate: bool = True) -> None:
        """Insert or replace a job by id.

        Validates the schedule string and the timezone's shape before
        persisting. The timezone key is deliberately not resolved here — see
        :func:`~src.scheduled_research.models.validate_timezone_shape` — so
        executor lifecycle writes keep working on a host whose timezone
        database lacks a key that validated where the job was created.

        Args:
            job: The job to store.
            validate: When ``False``, skip schedule/timezone validation. Set by
                the executor when recording lifecycle state (RUNNING, FAILED,
                a retry time) for a job that is *already* persisted: such a
                write must always land, otherwise a record whose schedule no
                longer validates could never be marked failed and would retry
                every tick forever. Creation paths keep the default.

        Raises:
            ValueError: When ``job.schedule`` or ``job.timezone`` is malformed
                and *validate* is true.
            CorruptStoreError: When the existing store cannot be parsed.
        """
        if validate:
            validate_schedule(job.schedule)
            validate_timezone_shape(job.timezone)
        if self.sqlite:
            with self._connection() as db:
                self._put(db, job)
            return
        jobs = self.load()
        jobs[job.id] = job
        self.save(jobs)

    def get(self, job_id: str) -> Optional[ScheduledResearchJob]:
        """Return a job by id, or ``None`` when it does not exist.

        Args:
            job_id: Job identifier.

        Returns:
            The matching job or ``None``.
        """
        if self.sqlite:
            with self._connection() as db:
                row = db.execute("SELECT row FROM jobs WHERE id=?", (job_id,)).fetchone()
                return self._decode(row[0]) if row else None
        return self.load().get(job_id)

    def list_jobs(
        self,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[ScheduledResearchJob]:
        """Return jobs, optionally filtered by status.

        Args:
            status: When provided, include only jobs whose status matches this
                string (e.g. ``"pending"``).
            limit: Maximum number of jobs to return (newest first by
                ``created_at``).

        Returns:
            A list of at most *limit* jobs sorted descending by ``created_at``.
        """
        jobs = list(self.load().values())
        if status is not None:
            jobs = [j for j in jobs if j.status.value == status]
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs[:limit]

    def delete(self, job_id: str) -> bool:
        """Remove a job by id.

        Args:
            job_id: Identifier of the job to remove.

        Returns:
            ``True`` when the job was found and removed; ``False`` when it was
            not in the store.
        """
        if self.sqlite:
            with self._connection() as db:
                return bool(db.execute("DELETE FROM jobs WHERE id=?", (job_id,)).rowcount)
        jobs = self.load()
        if job_id not in jobs:
            return False
        del jobs[job_id]
        self.save(jobs)
        return True

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _quarantine(self, cause: str) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        quarantined = self.path.with_name(f"{self.path.name}.corrupt-{ts}")
        try:
            os.replace(self.path, quarantined)
            logger.error(
                "scheduled-research store %s corrupt (%s) — quarantined to %s",
                self.path,
                cause,
                quarantined,
            )
        except OSError:
            logger.error(
                "scheduled-research store %s corrupt (%s) — quarantine rename failed",
                self.path,
                cause,
                exc_info=True,
            )
            return self.path
        return quarantined

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        except OSError:
            logger.debug("parent-dir fsync unsupported on %s", directory, exc_info=True)
        finally:
            os.close(dir_fd)

    @staticmethod
    def _envelope(jobs: Dict[str, ScheduledResearchJob]) -> dict:
        return {
            "schema_version": _SCHEMA_VERSION,
            "jobs": [j.to_dict() for j in jobs.values()],
        }

    @staticmethod
    def _extract_jobs(envelope: object) -> List[dict]:
        if not isinstance(envelope, dict):
            raise ValueError("store root is not a JSON object")
        jobs = envelope.get("jobs")
        if not isinstance(jobs, list):
            raise ValueError("store 'jobs' is missing or not a list")
        if not all(isinstance(item, dict) for item in jobs):
            raise ValueError("store 'jobs' contains a non-object entry")
        return jobs
