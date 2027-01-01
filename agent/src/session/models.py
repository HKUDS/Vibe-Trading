"""Session data models for the core Session, Message, and Attempt entities."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional

from src.tools.redaction import redact_text


# Public attempt ids are opaque. Only host-generated reporting turns use
# this namespace, so older readers can keep their strict JSON field sets.
WAKE_PREFIX = "wake-"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AuthMethod(str, Enum):
    """How a request proved it was allowed in."""

    #: One process-wide static bearer key. Authorises, cannot identify.
    SHARED_KEY = "shared_key"
    #: No key configured; the request came from loopback and was trusted.
    LOOPBACK_TRUST = "loopback_trust"
    #: Named human authenticated through an identity provider.
    FEDERATED_IDENTITY = "federated_identity"


#: Auth methods that can attribute an action to a named human. Everything else
#: proves only that *somebody with the secret* acted.
ATTRIBUTABLE_AUTH_METHODS: frozenset[AuthMethod] = frozenset({AuthMethod.FEDERATED_IDENTITY})


@dataclass(frozen=True)
class Principal:
    """Represent authentication, with named attribution available only through an identity provider."""

    subject: str
    auth_method: AuthMethod
    tenant: Optional[str] = None
    display_name: Optional[str] = None
    attributable: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        if not str(self.subject).strip():
            raise ValueError("a principal must have a non-empty subject")
        object.__setattr__(
            self, "attributable", self.auth_method in ATTRIBUTABLE_AUTH_METHODS
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the principal to a JSON-safe dictionary.

        Returns:
            A JSON-safe dictionary including the authentication method and computed attributable
            flag.
        """
        return {
            "subject": self.subject,
            "auth_method": self.auth_method.value,
            "tenant": self.tenant,
            "display_name": self.display_name,
            "attributable": self.attributable,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Principal:
        """Rebuild a principal from its serialized form.

        Args:
            data: Dictionary produced by to_dict. Attribution is recomputed from auth_method.

        Returns:
            The reconstructed principal.

        Raises:
            KeyError: If subject or auth_method is missing.
            ValueError: If auth_method is unknown.
        """
        return cls(
            subject=data["subject"],
            auth_method=AuthMethod(data["auth_method"]),
            tenant=data.get("tenant"),
            display_name=data.get("display_name"),
        )


class SessionStatus(str, Enum):
    """Session lifecycle states."""

    ACTIVE = "active"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class AttemptStatus(str, Enum):
    """Statuses for a single execution attempt."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_USER = "waiting_user"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


@dataclass
class Session:
    """A multi-turn conversation session."""

    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str = ""
    status: SessionStatus = SessionStatus.ACTIVE
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    last_attempt_id: Optional[str] = None
    config: Dict[str, Any] = field(default_factory=dict)
    owner: Optional[Principal] = None
    forked_from_session_id: Optional[str] = None
    forked_from_turn_id: Optional[str] = None
    pinned_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the session to a dictionary.

        Returns:
            Session fields with the status value and serialized owner, if present.
        """
        data = asdict(self)
        if self.pinned_at is None:
            data.pop("pinned_at")
        data["status"] = self.status.value
        data["owner"] = self.owner.to_dict() if self.owner else None
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Session:
        """Deserialize a session from a dictionary.

        Args:
            data: Dictionary produced from parsed JSON, with a status value and optional serialized
                owner.

        Returns:
            A Session instance.
        """
        data = dict(data)
        if not isinstance(data.get("pinned_at"), str):
            data.pop("pinned_at", None)
        if "status" in data:
            data["status"] = SessionStatus(data["status"])
        owner = data.get("owner")
        if isinstance(owner, dict):
            data["owner"] = Principal.from_dict(owner)
        elif owner is None:
            data.pop("owner", None)
        return cls(**data)


@dataclass
class Message:
    """A session message such as user input or system output."""

    message_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str = ""
    role: str = "user"
    content: str = ""
    created_at: str = field(default_factory=_utc_now_iso)
    linked_attempt_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the message to a dictionary.

        Returns:
            A dictionary containing all message fields.
        """
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Message:
        """Deserialize a message from a dictionary.

        Args:
            data: Dictionary produced from parsed JSON.

        Returns:
            A Message instance.
        """
        data = dict(data)
        return cls(**data)


@dataclass
class Attempt:
    """A strategy execution attempt corresponding to one pipeline run."""

    attempt_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str = ""
    parent_attempt_id: Optional[str] = None
    status: AttemptStatus = AttemptStatus.PENDING
    prompt: str = ""
    run_dir: Optional[str] = None
    summary: Optional[str] = None
    created_at: str = field(default_factory=_utc_now_iso)
    started_at: Optional[float] = None
    completed_at: Optional[str] = None
    error: Optional[str] = None
    metrics: Optional[Dict[str, Any]] = None
    queued_input_id: Optional[str] = None
    background_wake: bool = False
    duplex: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the attempt to a dictionary.

        Returns:
            Attempt fields with the status value and queued_input_id when set.
        """
        data = asdict(self)
        if not self.duplex:
            data.pop("duplex")
        if not self.background_wake:
            data.pop("background_wake")
        if self.queued_input_id is None:
            data.pop("queued_input_id")
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Attempt:
        """Deserialize an attempt from a dictionary.

        Args:
            data: Dictionary produced from parsed JSON, with a status value if present.

        Returns:
            An Attempt instance with any stored error text redacted.
        """
        data = dict(data)
        if "status" in data:
            data["status"] = AttemptStatus(data["status"])
        if str(data.get("attempt_id", "")).startswith(WAKE_PREFIX):
            data["background_wake"] = True
        if data.get("error"):
            data["error"] = redact_text(data["error"])
        return cls(**data)

    @classmethod
    def wake(cls, session_id: str, parent_attempt_id: str, prompt: str) -> Attempt:
        """Create a reporting turn in the host-owned attempt namespace.

        Args:
            session_id: Owner of the completed work.
            parent_attempt_id: Last completed turn.
            prompt: Host instructions for the reporting model.

        Returns:
            A tool-free wake attempt.
        """
        return cls(attempt_id=WAKE_PREFIX + uuid.uuid4().hex[:12], session_id=session_id,
                   parent_attempt_id=parent_attempt_id, prompt=prompt, background_wake=True)

    def storage_record(self) -> Dict[str, Any]:
        """Return an attempt readable by the pre-duplex session store.

        Returns:
            Durable attempt fields. Duplex controls only the live invocation.
            Older explicit wake markers remain readable on unprefixed attempts.
        """
        data = self.to_dict()
        data.pop("duplex", None)
        if self.attempt_id.startswith(WAKE_PREFIX):
            data.pop("background_wake", None)
        return data

    def mark_running(self) -> None:
        """Mark the attempt as running and record when execution began."""
        self.status = AttemptStatus.RUNNING
        self.started_at = time.time()
        self.completed_at = None

    def mark_completed(self, summary: Optional[str] = None) -> None:
        """Mark the attempt as completed.

        Args:
            summary: Execution summary. The existing summary is kept if this is empty or None.
        """
        self._mark_terminal(AttemptStatus.COMPLETED)
        if summary:
            self.summary = summary

    def mark_waiting_user(self, summary: Optional[str] = None) -> None:
        """Pause the attempt while a structured question awaits an answer.

        Args:
            summary: Optional question or reply text to store as the attempt summary.
        """
        self._mark_terminal(AttemptStatus.WAITING_USER)
        if summary:
            self.summary = summary

    def mark_failed(self, error: str) -> None:
        """Mark the attempt as failed.

        Args:
            error: Error message to redact before storing.
        """
        self._mark_terminal(AttemptStatus.FAILED)
        self.error = redact_text(error)

    def mark_cancelled(self, reason: str = "") -> None:
        """Mark the attempt as user-cancelled.

        Args:
            reason: Optional free-text reason, redacted before storing.
        """
        self._mark_terminal(AttemptStatus.CANCELLED)
        if reason:
            self.error = redact_text(reason)

    def mark_interrupted(self, reason: str = "") -> None:
        """Mark the attempt as interrupted by process lifecycle.

        Args:
            reason: Optional explanation of the interruption, redacted before storing.
        """
        self._mark_terminal(AttemptStatus.INTERRUPTED)
        if reason:
            self.error = redact_text(reason)

    def _mark_terminal(self, status: AttemptStatus) -> None:
        self.status = status
        self.completed_at = _utc_now_iso()


class SessionBusyError(RuntimeError):
    """Raised when a session already has an in-flight run."""
