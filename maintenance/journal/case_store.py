"""Local, transactional case history. Recompute each evidence revision on replay."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import sqlite3

from .case_checks import ROUTES, assess
from .replay_thesis_evidence import _read_object, _MAX_BYTES
from .review_bundle import _publish_new_file

ROLES = {"coordinator", "trade_operations", "market_data_quality", "reviewer"}
DEFAULT_TEAM = {
    "lead": "coordinator",
    "ops": "trade_operations",
    "data": "market_data_quality",
    "check": "reviewer",
}
_ACTIONS = {"open", "assign", "submit", "return", "approve", "close"}


def _digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _encode(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _check(test: object, reason: str) -> None:
    if not test:
        raise ValueError(reason)


def _label(text: str) -> None:
    _check(
        isinstance(text, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", text), "invalid identifier"
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _connection(root: Path) -> sqlite3.Connection:
    return sqlite3.connect((root / "cases.sqlite").resolve().as_uri() + "?mode=rw", uri=True)


def initialize(root: Path, members: dict | None = None) -> None:
    members = DEFAULT_TEAM if members is None else members
    for name, role in members.items():
        _label(name)
        _check(isinstance(role, str) and role in ROLES, "invalid local role")
    _check(set(members.values()) == ROLES, "supply members for all four roles")
    _check(len(set(k.lower() for k in members)) == len(members), "ambiguous member names")
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    policy = {}
    for actor, role in members.items():
        token = secrets.token_hex(32).encode()
        _publish_new_file(root / "keys" / (actor + ".key"), token)
        policy[actor] = {"role": role, "key_sha256": _digest(token)}
    _publish_new_file(root / "team.json", _encode(policy))
    with closing(sqlite3.connect(root / "cases.sqlite")) as db:
        db.executescript("""
        CREATE TABLE objects(digest TEXT PRIMARY KEY, payload BLOB NOT NULL);
        CREATE TABLE events(case_id TEXT, seq INTEGER, payload BLOB NOT NULL, digest TEXT NOT NULL,
                            PRIMARY KEY(case_id,seq));
        """)


def _object(db: sqlite3.Connection, digest: str) -> bytes:
    row = db.execute("SELECT payload FROM objects WHERE digest=?", (digest,)).fetchone()
    _check(row is not None and _digest(row[0]) == digest, "missing or changed case evidence")
    return row[0]


def _transition(
    db: sqlite3.Connection, team: dict, state: dict, command: dict, at: datetime,
    reports: dict | None = None,
) -> dict:
    action = command["action"]
    actor = command["actor"]
    role = team[actor]["role"]
    args = command["args"]
    refs = command["objects"]
    previous = state.get("status")
    _check(action in _ACTIONS and previous != "closed", "case is closed or action unknown")
    _check((action == "open") == (previous is None), "case already exists or is missing")
    _check(command["prior"] == state.get("head"), "stale case head")
    if action in ("open", "assign", "close"):
        _check(role == "coordinator", "coordinator required")
    elif action == "submit":
        _check(actor == state.get("owner") and role == state["route"], "assigned owner required")
    else:
        _check(role == "reviewer" and actor != state.get("owner"), "independent reviewer required")
    if action not in ("open", "submit"):
        _check(not refs, "unexpected evidence")
    if action == "open":
        _check(
            set(args) == {"kind", "options", "source_sha256"} and args["kind"] in ROUTES, "invalid case kind"
        )
        _check(refs.get("source") == args["source_sha256"], "source SHA256 mismatch")
        state.update(
            kind=args["kind"],
            options=args["options"],
            route=ROUTES[args["kind"]],
            source=refs["source"],
            initial=refs["evidence"],
            initial_snapshot=refs.get("snapshot"),
            revision=0,
        )
        if args["kind"] == "allocation" and "run" in refs:
            state["strategy_record"] = refs["run"]
    elif action == "assign":
        _check(set(args) == {"owner"} and previous == "open", "assignment requires open case")
        _check(team.get(args["owner"], {}).get("role") == state["route"], "incorrect owner role")
        state.update(owner=args["owner"], status="assigned")
    elif action == "submit":
        _check(not args and previous in ("assigned", "returned", "pending", "approved"), "cannot submit")
    elif action == "return":
        _check(not args and previous in ("pending", "approved"), "no active submission to return")
        state.update(status="returned", approval=None)
    elif action == "approve":
        _check(set(args) == {"minutes"} and previous in ("pending", "approved"), "no submission to approve")
        _check(not state["check"]["issues"], "unresolved findings")
        minutes = args["minutes"]
        _check(type(minutes) is int and minutes > 0, "positive approval lifetime required")
        state.update(
            status="approved",
            approval=dict(
                reviewer=actor,
                revision=state["revision"],
                submission=state["submission"],
                expires_at=(at + timedelta(minutes=minutes)).isoformat(),
            ),
        )
    elif action == "close":
        _check(not args and previous == "approved", "current approval required")
        approval = state["approval"]
        _check(
            approval["submission"] == state["submission"]
            and approval["revision"] == state["revision"]
            and not state["check"]["issues"],
            "approval does not cover current evidence",
        )
        _check(at < datetime.fromisoformat(approval["expires_at"]), "approval expired")
        state.update(status="closed", closed_by=actor, closed_at=at.isoformat())
    if action in ("open", "submit"):
        required = {"evidence"}
        if action == "open":
            required.add("source")
            if "strategy_record" in state:
                required.add("run")
        if state["kind"] == "calendar":
            required.add("snapshot")
        _check(set(refs) == required, "wrong evidence set for case")
        check = assess(
            state["kind"],
            _object(db, state["source"]),
            _object(db, refs["evidence"]),
            _object(db, refs["snapshot"]) if "snapshot" in refs else None,
            state["options"],
            _object(db, state["initial"]),
            _object(db, state["initial_snapshot"]) if state["initial_snapshot"] else None,
        )
        if state["kind"] == "allocation":
            # Keep full reports out of the append-only event log. New submissions
            # pin the deterministic report; replay of older cases stays possible.
            report = check.pop("performance")
            if "strategy_record" in state:
                from .strategy_case import verify_link

                check["strategy_run"] = verify_link(
                    _object(db, state["strategy_record"]), _object(db, refs["evidence"]), report
                )
            if "performance_schema" in command:
                _check(report["schema"] == command["performance_schema"], "unexpected performance schema")
                check["performance_sha256"] = _digest(_encode(report))
            if reports is not None:
                reports[f'v{state["revision"] + 1}'] = report
        if action == "open":
            _check(check["issues"], "no exception found")
        else:
            _check(check["scope"] == state["check"]["scope"], "changed case scope")
        state.update(
            check=check,
            approval=None,
            revision=state["revision"] + 1,
            status="open" if action == "open" else "pending",
            submission=_digest(_encode(command)),
        )
    return dict(
        status=state["status"],
        revision=state["revision"],
        submission=state["submission"],
        approval=state.get("approval"),
        check=state["check"],
    )


def _replay(
    db: sqlite3.Connection, case_id: str, team: dict, team_sha: str, reports: dict | None = None,
) -> tuple[dict, list]:
    state = {}
    events = []
    seen = set()
    last = None
    for seq, payload, digest in db.execute(
        "SELECT seq,payload,digest FROM events WHERE case_id=? ORDER BY seq", (case_id,)
    ):
        _check(seq == len(events) + 1 and _digest(payload) == digest, "case event integrity failure")
        event = _read_object(payload, "case event")
        command = event["command"]
        _check(event["team_sha256"] == team_sha and command["case_id"] == case_id, "team or case changed")
        _check(command["request"] not in seen, "duplicate request in log")
        seen.add(command["request"])
        at = datetime.fromisoformat(event["at"])
        _check(at.tzinfo is not None and (last is None or at >= last), "invalid event chronology")
        last = at
        result = _transition(db, team, state, command, at, reports)
        _check(_encode(result) == _encode(event["result"]), "case replay disagrees with recorded result")
        state["head"] = digest
        events.append(dict(**event, head=digest))
    return state, events


def _expired(state: dict) -> bool:
    return state["status"] == "approved" and _now() >= datetime.fromisoformat(state["approval"]["expires_at"])


def authenticate(root: Path, key: bytes) -> tuple[dict, str, str]:
    """Resolve one local role against the current desk policy."""
    policy = (root / "team.json").read_bytes()
    team = _read_object(policy, "team")
    fingerprint = _digest(key)
    actors = [
        name for name, entry in team.items() if secrets.compare_digest(entry["key_sha256"], fingerprint)
    ]
    _check(len(actors) == 1, "invalid local key")
    actor = actors[0]
    team_sha = _digest(policy)
    return team, actor, team_sha


def process(
    root: Path,
    key: bytes,
    case_id: str | None,
    action: str = "show",
    *,
    request: str | None = None,
    head: str | None = None,
    note: str = "",
    args: dict | None = None,
    objects: dict[str, bytes] | None = None,
    export: Path | None = None,
) -> dict:
    """Authenticate a local role and apply one optimistic, idempotent transition."""
    if action != "list":
        _label(case_id)
    team, actor, team_sha = authenticate(root, key)
    with closing(_connection(root)) as db, db:
        db.execute("BEGIN" if action in ("show", "list") else "BEGIN IMMEDIATE")
        if action == "list":
            rows = []
            for (identifier,) in db.execute("SELECT DISTINCT case_id FROM events ORDER BY case_id"):
                current, _ = _replay(db, identifier, team, team_sha)
                rows.append(
                    dict(
                        case_id=identifier,
                        kind=current["kind"],
                        owner=current.get("owner"),
                        status=current["status"],
                        revision=current["revision"],
                        head=current["head"],
                        issues=len(current["check"]["issues"]),
                        approval=current["approval"],
                        approval_expired=_expired(current),
                    )
                )
            return dict(cases=rows)
        reports = {} if action == "show" else None
        state, events = _replay(db, case_id, team, team_sha, reports)
        if action == "show":
            _check(events, "unknown case")
            _check(head is None or state["head"] == head, "unexpected case head")
            if export is not None:
                export.mkdir(mode=0o700, parents=True, exist_ok=False)
                for event in events:
                    version = event["result"]["revision"]
                    for name, digest in event["command"]["objects"].items():
                        _publish_new_file(export / f"v{version}-{name}", _object(db, digest))
                for version, report in reports.items():
                    _publish_new_file(export / f"{version}-performance.json", _encode(report))
            record = dict(case_id=case_id, state=state, events=events, approval_expired=_expired(state))
            if "strategy_record" in state:
                record["strategy_record"] = _read_object(_object(db, state["strategy_record"]), "strategy record")
            if reports:
                record["performance"] = reports
            return record
        _label(request)
        _check(isinstance(note, str) and 0 < len(note.strip()) <= 512, "supply a short audit note")
        objects = objects or {}
        for payload in objects.values():
            _check(0 < len(payload) <= _MAX_BYTES, "invalid evidence size")
        refs = {k: _digest(v) for k, v in objects.items()}
        if action in ("open", "submit"):
            _check("evidence" in refs, "missing evidence")
        if action == "open":
            _check("source" in refs, "missing original source")
        command = dict(
            case_id=case_id,
            action=action,
            actor=actor,
            request=request,
            prior=head,
            note=note,
            args=args or {},
            objects=refs,
        )
        for event in events:
            if event["command"]["request"] == request:
                original = event["command"].copy()
                original.pop("performance_schema", None)
                _check(
                    _encode(command) == _encode(original),
                    "request ID already used for different input",
                )
                return dict(case_id=case_id, state=state, retry=True, applied_head=event["head"])
        if (action == "open" and args and args.get("kind") == "allocation") or (
            action == "submit" and state.get("kind") == "allocation"
        ):
            command["performance_schema"] = "journal.attribution.v1"
        for name, payload in objects.items():
            db.execute("INSERT OR IGNORE INTO objects VALUES(?,?)", (refs[name], payload))
        at = _now()
        _check(not events or at >= datetime.fromisoformat(events[-1]["at"]), "clock moved backwards")
        result = _transition(db, team, state, command, at)
        payload = _encode(dict(team_sha256=team_sha, at=at.isoformat(), command=command, result=result))
        _check(len(payload) <= _MAX_BYTES, "case event too large")
        digest = _digest(payload)
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (case_id, len(events) + 1, payload, digest))
        state["head"] = digest
        return dict(case_id=case_id, state=state, retry=False, applied_head=digest)
