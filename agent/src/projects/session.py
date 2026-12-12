"""The research project a session works on, as seen during one turn (#2518).

A session works on zero or one project. Which one is a ``project`` key in the
session's ``state`` thread items, beside ``loaded_tools`` and ``identity``::

    {"id": "prj_...", "pinned": false, "summary_digest": "...", "summary_turn": "..."}

``None`` means the session was detached. A session without the key was never
attached.

Tools run in worker threads on a copied context, so a ContextVar set inside a
tool would be lost. The runtime therefore binds one mutable :class:`SessionProject`
per turn before the loop starts; ``project_write`` mutates that shared object,
and the loop's ``sync_state`` writes it to the thread after each tool batch and
at turn end. The object is sealed when the turn ends, so a save that timed out
and finishes late cannot change a later turn.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, Optional

from src.projects.store import ProjectRefused

#: Policies a session creator may write into ``session.config["attach_policy"]``.
ATTACH_POLICIES = ("auto", "explicit")
#: Policy of a session whose creator wrote none (every pre-upgrade session).
DEFAULT_ATTACH_POLICY = "explicit"

_CURRENT: ContextVar[Optional["SessionProject"]] = ContextVar("vibe_trading_session_project", default=None)


class SessionProject:
    """One turn's view of the session's attached project.

    Args:
        session_id: Session the turn belongs to; None for child agents and
            other session-less runs, which never attach.
        turn_id: The turn.
        policy: ``auto`` (the first research save attaches) or ``explicit``.
        state: The session's ``project`` state value at turn start.
        export_identity: The turn ledger's snapshot exporter for tools.
    """

    def __init__(self, session_id: str | None, turn_id: str | None, *, policy: str = DEFAULT_ATTACH_POLICY,
                 state: Any = None, export_identity: Callable[[], dict[str, Any]] | None = None) -> None:
        """Restore the attach from the session state."""
        self.session_id = session_id or None
        self.turn_id = turn_id or None
        self._export_identity = export_identity
        self.policy = policy if policy in ATTACH_POLICIES else DEFAULT_ATTACH_POLICY
        state = state if isinstance(state, dict) else {}
        project_id = state.get("id")
        self.project_id: str | None = project_id if isinstance(project_id, str) and project_id else None
        self.pinned = bool(state.get("pinned")) and self.project_id is not None
        digest = state.get("summary_digest")
        self.summary_digest: str | None = digest if isinstance(digest, str) else None
        summary_turn = state.get("summary_turn")
        self.summary_turn: str | None = summary_turn if isinstance(summary_turn, str) else None
        #: Whether this turn changed the attach (or the summary bookkeeping).
        self.changed = False
        #: The attach changes this turn made, in order, for the tool reply and the trace.
        self.switches: list[dict[str, Any]] = []
        self._sealed = False
        self._lock = threading.Lock()

    @property
    def identity_snapshot(self) -> dict[str, Any] | None:
        """Export the current turn's identity ledger when a tool needs it.

        Returns:
            A detached snapshot, or None if no ledger was bound.
        """
        return self._export_identity() if self._export_identity is not None else None

    @property
    def attached(self) -> bool:
        """Whether a project is attached.

        Returns:
            True when the session works on a project.
        """
        return self.project_id is not None

    def state(self) -> dict[str, Any] | None:
        """The value to store under the session state's ``project`` key.

        Returns:
            The attach record, or None when detached.
        """
        if self.project_id is None:
            return None
        return {"id": self.project_id, "pinned": self.pinned, "summary_digest": self.summary_digest,
                "summary_turn": self.summary_turn}

    def check_target(self, project_id: str) -> None:
        """Refuse a save into another project while the session is pinned.

        Args:
            project_id: Project the save writes into.

        Raises:
            ProjectRefused: When the session is pinned to a different project.
        """
        if self.pinned and self.project_id is not None and project_id != self.project_id:
            raise ProjectRefused(
                f"this session is pinned to project {self.project_id}; the user must detach it "
                "(Web or CLI) before saving to another project"
            )

    def after_save(self, project_id: str) -> dict[str, Any] | None:
        """Attach or switch after a successful save into ``project_id``.

        An unattached session attaches only under the ``auto`` policy. An
        attached, unpinned session switches to the project the save named.

        Args:
            project_id: Project the save wrote into.

        Returns:
            The attach change, or None when nothing changed.
        """
        if self.session_id is None or project_id == self.project_id:
            return None
        if self.project_id is None and self.policy != "auto":
            return None
        return self.attach(project_id, reason="save")

    def attach(self, project_id: str, *, pinned: bool = False, reason: str = "attach") -> dict[str, Any] | None:
        """Attach the session to a project.

        Args:
            project_id: Project to attach.
            pinned: Whether the attach is the user's (a save to another project is then refused).
            reason: Why: ``attach`` or ``save``.

        Returns:
            The change made, or None when already attached to it.

        Raises:
            ProjectRefused: Outside a session, after the turn ended, or when
                pinned to another project.
        """
        with self._lock:
            self.check_open()
            if self.session_id is None:
                raise ProjectRefused("attach needs a session; this run has none")
            self.check_target(project_id)
            # Only the user pins, and only the user unpins (by detaching).
            pinned = pinned or (self.pinned and project_id == self.project_id)
            if project_id == self.project_id and pinned == self.pinned:
                return None
            change = {"from": self.project_id, "to": project_id, "pinned": pinned, "reason": reason}
            if project_id != self.project_id:
                self.summary_digest = None
                self.summary_turn = None
            self.project_id = project_id
            self.pinned = pinned
            self.changed = True
            self.switches.append(change)
            return change

    def detach(self) -> dict[str, Any] | None:
        """Detach the session from its project.

        Returns:
            The change made, or None when nothing was attached.

        Raises:
            ProjectRefused: After the turn ended, or when the user pinned the attach.
        """
        with self._lock:
            self.check_open()
            if self.project_id is None:
                return None
            if self.pinned:
                raise ProjectRefused(
                    f"project {self.project_id} was attached by the user; only the user can detach it (Web or CLI)"
                )
            change = {"from": self.project_id, "to": None, "pinned": False, "reason": "detach"}
            self.project_id = None
            self.pinned = False
            self.summary_digest = None
            self.summary_turn = None
            self.changed = True
            self.switches.append(change)
            return change

    def record_summary(self, digest: str, turn_id: str | None) -> None:
        """Remember which project summary the model was last sent.

        Args:
            digest: Digest of the summary text.
            turn_id: Turn whose user message carried it.
        """
        with self._lock:
            if self._sealed:
                return
            self.summary_digest = digest
            self.summary_turn = turn_id
            self.changed = True

    def seal(self) -> None:
        """End the turn: later attach changes are refused."""
        with self._lock:
            self._sealed = True

    def check_open(self) -> None:
        """Refuse a write that arrives after the turn ended.

        A tool call that outlived the tool timeout still runs to completion in
        its worker thread; the model has moved on, so it must not write.

        Raises:
            ProjectRefused: After :meth:`seal`.
        """
        if self._sealed:
            raise ProjectRefused("the turn that made this call has ended; nothing was saved or changed")


def bind(project: SessionProject) -> Token:
    """Make ``project`` the current turn's session project.

    Args:
        project: The turn's object.

    Returns:
        Token for :func:`unbind`.
    """
    return _CURRENT.set(project)


def unbind(token: Token) -> None:
    """Restore the binding :func:`bind` replaced.

    Args:
        token: What :func:`bind` returned.
    """
    _CURRENT.reset(token)


def current() -> SessionProject | None:
    """The current turn's session project.

    Returns:
        The bound object, or None outside a turn.
    """
    return _CURRENT.get()


def provenance() -> dict[str, str | None]:
    """Session and turn to record on a write a producer makes on its own.

    Returns:
        ``session_id`` and ``turn_id`` of the bound turn (the session from the
        LLM session context when no turn is bound), each None when unknown.
    """
    from src.providers.session_context import current_llm_session_id

    project = current()
    session_id = (project.session_id if project is not None else None) or current_llm_session_id() or None
    return {"session_id": session_id, "turn_id": project.turn_id if project is not None else None}


def attach_policy(session_id: str | None, sessions_dir: Path) -> str:
    """Read the attach policy its creator wrote into the session config.

    Args:
        session_id: Session to look up.
        sessions_dir: Session store root.

    Returns:
        ``auto`` or ``explicit``; ``explicit`` when the session, its config or
        the key is missing.
    """
    if not session_id:
        return DEFAULT_ATTACH_POLICY
    from src.session.store import SessionStore

    try:
        session = SessionStore(base_dir=sessions_dir).get_session(session_id)
    except Exception:  # noqa: BLE001 - an unreadable record reads as the default
        return DEFAULT_ATTACH_POLICY
    value = (session.config or {}).get("attach_policy") if session is not None else None
    return value if value in ATTACH_POLICIES else DEFAULT_ATTACH_POLICY


def session_state_project(session_id: str, sessions_dir: Path) -> dict[str, Any] | None:
    """Fold a session's thread state items into its ``project`` value.

    Used outside a turn (goal completion, session tools), where no
    :class:`SessionProject` is bound.

    Args:
        session_id: Session to read.
        sessions_dir: Session store root.

    Returns:
        The latest ``project`` state value, or None when never attached or detached.
    """
    from src.session.thread import ThreadLog

    path = Path(sessions_dir) / session_id / "thread.jsonl"
    if not path.is_file():
        return None
    value: Any = None
    for item in ThreadLog(path).read():
        if item.type == "state" and "project" in item.data:
            value = item.data["project"]
    return value if isinstance(value, dict) and value.get("id") else None


def pin_offline(session_id: str, project_id: str | None, sessions_dir: Path) -> dict[str, Any] | None:
    """Attach (pinned) or detach a session from a process with no session service: the CLI.

    It appends the same state item ``SessionService.set_project`` writes. It
    sees only the session record on disk, so it refuses while the session's
    last attempt is still pending or running; an API server in another
    process attaches through ``PUT /sessions/{id}/project`` instead.

    Args:
        session_id: Session to change.
        project_id: Project to attach, or None to detach.
        sessions_dir: Session store root.

    Returns:
        The new ``project`` state value (None when detached).

    Raises:
        ValueError: If the session or the project does not exist.
        ProjectRefused: While a turn of the session is pending or running.
    """
    import uuid

    from src.projects.shared import get_store
    from src.session.store import SessionStore

    store = SessionStore(base_dir=Path(sessions_dir))
    session = store.get_session(session_id)
    if session is None:
        raise ValueError(f"Session {session_id} not found")
    if session.last_attempt_id:
        attempt = store.get_attempt(session_id, session.last_attempt_id)
        status = getattr(getattr(attempt, "status", None), "value", getattr(attempt, "status", None))
        if status in ("pending", "running"):
            raise ProjectRefused("a turn of this session is running; change the project when it finishes")
    value = None
    if project_id is not None:
        record = get_store().get_project(project_id)
        if record is None:
            raise ValueError(f"Project {project_id} not found")
        value = {"id": record.project_id, "pinned": True, "summary_digest": None, "summary_turn": None}
    store.thread_log(session_id).append("state", f"project-{uuid.uuid4().hex[:12]}", project=value)
    return value
