"""Pairing store for DM sender approval.

Persistent storage at ``~/.vibe-trading/pairing.json`` keeps approved senders
and pending pairing codes per channel.  The store is designed for
private-assistant scale: small JSON file, simple locking, no external DB.
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
import string
import threading
import time
from pathlib import Path
from typing import Any

from src.config.paths import get_data_dir

logger = logging.getLogger(__name__)

# threading.Lock is used so store functions remain callable from both sync CLI
# and async channel handlers.  At private-assistant scale (small JSON file,
# sub-millisecond operations) the brief block is acceptable.
_LOCK = threading.Lock()
_ALPHABET = string.ascii_uppercase + string.digits
_CODE_LENGTH = 8  # e.g. ABCD-EFGH
_TTL_DEFAULT_S = 600  # 10 minutes
_MAX_PENDING_CODES = 100

# Stat-keyed read cache guarded by _LOCK: avoids re-opening and re-parsing
# pairing.json on every inbound is_approved() check when the file has not
# changed on disk (keyed by path + dev/ino/size/mtime_ns so external writes
# and test monkeypatches of _store_path() invalidate automatically).
_CACHE_KEY: tuple[str, int, int, int, int] | None = None
_CACHE_DATA: dict[str, Any] | None = None


def _store_path() -> Path:
    return get_data_dir() / "pairing.json"


def _empty_store() -> dict[str, Any]:
    return {"approved": {}, "pending": {}}


def _clone_store(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "approved": {ch: set(users) for ch, users in data.get("approved", {}).items()},
        "pending": {code: dict(info) for code, info in data.get("pending", {}).items()},
    }


def _stat_key(path: Path, st: os.stat_result) -> tuple[str, int, int, int, int]:
    return (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _invalidate_cache() -> None:
    global _CACHE_KEY, _CACHE_DATA
    _CACHE_KEY = None
    _CACHE_DATA = None


def _write_text_atomic(path: Path, text: str) -> None:
    """Write *text* to *path* atomically via a temp file + rename."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _normalize_store(raw: Any) -> dict[str, Any] | None:
    """Validate and normalize raw decoded JSON into the in-memory store shape."""
    if not isinstance(raw, dict):
        return None
    approved_raw = raw.get("approved")
    approved: dict[str, set[str]] = {}
    if isinstance(approved_raw, dict):
        for channel, users in approved_raw.items():
            if isinstance(users, (list, set, tuple)):
                approved[str(channel)] = {str(u) for u in users}
    pending_raw = raw.get("pending")
    pending: dict[str, dict[str, Any]] = {}
    if isinstance(pending_raw, dict):
        for code, info in pending_raw.items():
            if isinstance(info, dict):
                pending[str(code)] = dict(info)
    return {"approved": approved, "pending": pending}


def _find_active_code(
    pending: dict[str, Any], channel: str, sender_id: str, now: float
) -> str | None:
    """Return an existing non-expired code for ``(channel, sender_id)``, if any."""
    for existing_code, info in pending.items():
        if (
            info.get("channel") == channel
            and str(info.get("sender_id")) == sender_id
            and _expires_at(info) > now
        ):
            return existing_code
    return None


def _load() -> dict[str, Any]:
    """Load the pairing store, serving from stat-validated cache when unchanged.

    Callers MUST hold ``_LOCK`` and MUST NOT mutate the returned structure in
    place (call :func:`_clone_store` before modifying and saving).
    """
    global _CACHE_KEY, _CACHE_DATA
    path = _store_path()
    try:
        st = path.stat()
    except FileNotFoundError:
        _invalidate_cache()
        return _empty_store()
    except OSError:
        _invalidate_cache()
        logger.warning("Corrupted pairing store, resetting")
        return _empty_store()

    key = _stat_key(path, st)
    if _CACHE_KEY == key and _CACHE_DATA is not None:
        return _CACHE_DATA

    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
            read_st = os.fstat(f.fileno())
    except FileNotFoundError:
        _invalidate_cache()
        return _empty_store()
    except (json.JSONDecodeError, OSError):
        _invalidate_cache()
        logger.warning("Corrupted pairing store, resetting")
        return _empty_store()

    data = _normalize_store(raw)
    if data is None:
        _invalidate_cache()
        logger.warning("Corrupted pairing store, resetting")
        return _empty_store()

    _CACHE_KEY = _stat_key(path, read_st)
    _CACHE_DATA = data
    return data


def _save(data: dict[str, Any]) -> None:
    global _CACHE_KEY, _CACHE_DATA
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Convert sets back to lists for JSON serialization
    payload = {
        "approved": {ch: sorted(list(users)) for ch, users in data.get("approved", {}).items()},
        "pending": {code: dict(info) for code, info in data.get("pending", {}).items()},
    }
    try:
        _write_text_atomic(path, json.dumps(payload, indent=2, ensure_ascii=False))
    except Exception:
        _invalidate_cache()
        raise
    try:
        st = path.stat()
    except OSError:
        _invalidate_cache()
        return
    _CACHE_KEY = _stat_key(path, st)
    _CACHE_DATA = _clone_store(data)


def _expires_at(info: dict[str, Any]) -> float:
    try:
        ts = float(info.get("expires_at", 0))
    except (TypeError, ValueError):
        return 0.0
    return ts if math.isfinite(ts) else 0.0


def _gc_pending(data: dict[str, Any], *, now: float | None = None) -> int:
    """Remove expired pending entries in-place and return the count removed."""
    now_ts = time.time() if now is None else now
    pending: dict[str, Any] = data.get("pending", {})
    expired = [code for code, info in pending.items() if _expires_at(info) <= now_ts]
    for code in expired:
        del pending[code]
    return len(expired)


def generate_code(
    channel: str,
    sender_id: str,
    ttl: int = _TTL_DEFAULT_S,
) -> str | None:
    """Return an active pairing code for *sender_id* on *channel*.

    Reuses an existing non-expired code for ``(channel, sender_id)`` without
    rewriting ``pairing.json``. When creating a new code, expired entries are
    pruned first and total pending codes are capped at ``_MAX_PENDING_CODES``;
    returns ``None`` if the store is still at capacity.
    """
    with _LOCK:
        data = _load()
        now = time.time()
        sid = str(sender_id)
        pending: dict[str, Any] = data.get("pending", {})

        existing_code = _find_active_code(pending, channel, sid, now)
        if existing_code is not None:
            return existing_code

        updated = _clone_store(data)
        _gc_pending(updated, now=now)
        updated_pending: dict[str, Any] = updated.setdefault("pending", {})

        if len(updated_pending) >= _MAX_PENDING_CODES:
            logger.warning(
                "Pending pairing code cap (%d) reached; rejecting new code for %s@%s",
                _MAX_PENDING_CODES,
                sid,
                channel,
            )
            return None

        while True:
            raw = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))
            code = f"{raw[:4]}-{raw[4:]}"
            if code not in updated_pending:
                break

        updated_pending[code] = {
            "channel": channel,
            "sender_id": sid,
            "created_at": now,
            "expires_at": now + ttl,
        }
        _save(updated)
        logger.info("Generated pairing code %s for %s@%s", code, sid, channel)
        return code


def approve_code(code: str, *, restrict_channel: str | None = None) -> tuple[str, str] | None:
    """Approve a pending pairing code.

    Args:
        code: The pairing code to approve.
        restrict_channel: When set, only approve the code if its pending
            request belongs to this channel. A code on a different channel is
            treated as not-found (returns ``None``) so callers scoped to one
            channel cannot approve — or even probe the existence of — pairing
            requests on other channels.

    Returns ``(channel, sender_id)`` on success, or ``None`` if the code
    does not exist, has expired, or is out of the requested channel scope.
    """
    with _LOCK:
        data = _load()
        now = time.time()
        pending: dict[str, Any] = data.get("pending", {})
        info = pending.get(code)
        if info is None or _expires_at(info) <= now:
            return None
        if restrict_channel is not None and info.get("channel") != restrict_channel:
            return None
        updated = _clone_store(data)
        _gc_pending(updated, now=now)
        popped = updated.get("pending", {}).pop(code)
        channel = popped["channel"]
        sender_id = str(popped["sender_id"])
        updated.setdefault("approved", {}).setdefault(channel, set()).add(sender_id)
        _save(updated)
        logger.info("Approved pairing code %s for %s@%s", code, sender_id, channel)
        return channel, sender_id


def deny_code(code: str, *, restrict_channel: str | None = None) -> bool:
    """Reject and discard a pending pairing code.

    Args:
        code: The pairing code to deny.
        restrict_channel: When set, only deny the code if its pending request
            belongs to this channel; a code on another channel is treated as
            not-found (returns ``False``).

    Returns ``True`` if the code existed (within scope) and was removed.
    """
    with _LOCK:
        data = _load()
        now = time.time()
        pending: dict[str, Any] = data.get("pending", {})
        info = pending.get(code)
        if info is None or _expires_at(info) <= now:
            return False
        if restrict_channel is not None and info.get("channel") != restrict_channel:
            return False
        updated = _clone_store(data)
        _gc_pending(updated, now=now)
        del updated.get("pending", {})[code]
        _save(updated)
        logger.info("Denied pairing code %s", code)
        return True


def is_approved(channel: str, sender_id: str) -> bool:
    """Check whether *sender_id* has been approved on *channel*."""
    with _LOCK:
        data = _load()
        approved: dict[str, set[str]] = data.get("approved", {})
        return str(sender_id) in approved.get(channel, set())


def list_pending(restrict_channel: str | None = None) -> list[dict[str, Any]]:
    """Return non-expired pending pairing requests.

    Args:
        restrict_channel: When set, return only requests for this channel.
            Used to scope a per-channel operator's view so they cannot see
            pending codes or sender IDs from other channels.
    """
    with _LOCK:
        data = _load()
        now = time.time()
        return [
            {"code": code, **info}
            for code, info in data.get("pending", {}).items()
            if _expires_at(info) > now
            and (restrict_channel is None or info.get("channel") == restrict_channel)
        ]


def revoke(channel: str, sender_id: str) -> bool:
    """Remove an approved sender from *channel*.

    Returns ``True`` if the sender was present and removed.
    """
    with _LOCK:
        data = _load()
        approved: dict[str, set[str]] = data.get("approved", {})
        users = approved.get(channel, set())
        sid = str(sender_id)
        if sid in users:
            updated = _clone_store(data)
            updated_approved = updated.get("approved", {})
            updated_users = updated_approved.get(channel, set())
            updated_users.discard(sid)
            if not updated_users:
                updated_approved.pop(channel, None)
            _save(updated)
            logger.info("Revoked %s from %s", sid, channel)
            return True
        return False


def get_approved(channel: str) -> list[str]:
    """Return all approved sender IDs for *channel*."""
    with _LOCK:
        data = _load()
        return sorted(data.get("approved", {}).get(channel, set()))


def format_pairing_reply(code: str) -> str:
    """Return the pairing-code message sent to unrecognised DM senders."""
    return (
        "Hi there! This assistant only responds to approved users.\n\n"
        f"Your pairing code is: `{code}`\n\n"
        "To get access, ask the owner to approve this code:\n"
        f"- In this chat: send `/pairing approve {code}`"
    )


def format_expiry(expires_at: float) -> str:
    """Return a human-readable expiry string (e.g. ``"120s"`` or ``"expired"``)."""
    remaining = int(expires_at - time.time())
    return f"{remaining}s" if remaining > 0 else "expired"


def handle_pairing_command(
    channel: str,
    subcommand_text: str,
    *,
    requesting_channel: str | None = None,
    is_global_operator: bool = True,
) -> str:
    """Execute a pairing subcommand and return the reply text.

    This is a pure function (no side effects other than store mutations)
    so it can be used from the CLI, the REST admin endpoint, and the IM
    channel runtime.

    Args:
        channel: The default channel used for single-argument ``revoke``.
        subcommand_text: The pairing subcommand and its arguments.
        requesting_channel: The channel the command arrived on. Used together
            with ``is_global_operator`` to scope a non-global operator to a
            single channel. ``None`` (the default) applies no channel scope.
        is_global_operator: ``True`` (the default) grants cross-channel
            authority and full request details — this is the behavior for the
            authenticated CLI/REST admin plane and for configured global
            operators. ``False`` restricts the caller to ``requesting_channel``:
            ``list`` shows only that channel, ``approve``/``deny`` act only on
            codes for that channel, and cross-channel ``revoke`` is refused.

    Returns:
        The reply text to send back to the caller.
    """
    parts = subcommand_text.split()
    sub = parts[0].lower() if parts else "list"
    arg = parts[1] if len(parts) > 1 else None

    # Non-global operators are pinned to the channel the command arrived on so
    # they cannot read, approve, or revoke pairing state on other channels.
    scope = None if is_global_operator else requesting_channel

    if sub in ("list",):
        pending = list_pending(restrict_channel=scope)
        if not pending:
            return "No pending pairing requests."
        lines = ["Pending pairing requests:"]
        for item in pending:
            expiry = format_expiry(item.get("expires_at", 0))
            lines.append(
                f"- `{item['code']}` | {item['channel']} | {item['sender_id']} | {expiry}"
            )
        return "\n".join(lines)

    elif sub == "approve":
        if arg is None:
            return "Usage: `/pairing approve <code>`"
        result = approve_code(arg, restrict_channel=scope)
        if result is None:
            return f"Invalid or expired pairing code: `{arg}`"
        ch, sid = result
        return f"Approved pairing code `{arg}` — {sid} can now access {ch}"

    elif sub == "deny":
        if arg is None:
            return "Usage: `/pairing deny <code>`"
        if deny_code(arg, restrict_channel=scope):
            return f"Denied pairing code `{arg}`"
        return f"Pairing code `{arg}` not found or already expired"

    elif sub == "revoke":
        if len(parts) == 2:
            return (
                f"Revoked {arg} from {channel}"
                if revoke(channel, arg)
                else f"{arg} was not in the approved list for {channel}"
            )
        if len(parts) == 3:
            if not is_global_operator and parts[1] != requesting_channel:
                return "Not authorized: cross-channel revoke requires a global operator."
            return (
                f"Revoked {parts[2]} from {arg}"
                if revoke(arg, parts[2])
                else f"{parts[2]} was not in the approved list for {arg}"
            )
        return "Usage: `/pairing revoke <user_id>` or `/pairing revoke <channel> <user_id>`"

    return (
        "Unknown pairing command.\n"
        "Usage: `/pairing [list|approve <code>|deny <code>|revoke <user_id>|revoke <channel> <user_id>]`"
    )
