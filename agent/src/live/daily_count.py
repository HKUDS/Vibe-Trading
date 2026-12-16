"""Per-broker daily order counter (UTC calendar day, atomic write).

Both MCP and direct SDK gates reject unreadable, invalid or future-dated
counters. Missing counters and valid earlier UTC dates start at zero.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import date as calendar_date
from datetime import datetime, timezone
from typing import BinaryIO, Iterator

try:  # POSIX advisory lock (Linux/macOS).
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows advisory byte-range lock.
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

from src.live.paths import broker_dir
from src.live.state_json import decode_state

_COUNTER_FILENAME = "trade_counter.json"
_LOCK_FILENAME = ".order_submit.lock"


class DailyOrderLockUnavailable(RuntimeError):
    """Raised when another process holds the broker's order permit lock."""


class DailyCountError(RuntimeError):
    """Raised when action-ID accounting cannot be trusted or persisted."""


def _counter_path(broker: str):
    return broker_dir(broker) / _COUNTER_FILENAME


def _utc_today() -> str:
    """Return today's UTC calendar date as ``YYYY-MM-DD``."""
    return datetime.now(timezone.utc).date().isoformat()


def _try_lock(handle: BinaryIO) -> None:
    """Acquire a non-blocking cross-process advisory lock."""
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    if msvcrt is not None:  # pragma: no cover - exercised on Windows CI
        # Lock byte 0 beyond EOF without writing a sentinel byte (see ledger.py).
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return
    raise OSError("no supported advisory lock backend")


def _unlock(handle: BinaryIO) -> None:
    """Release the platform advisory lock."""
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:  # pragma: no cover - exercised on Windows CI
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def daily_order_lock(broker: str) -> Iterator[None]:
    """Hold one non-blocking order-admission lock for ``broker``.

    The caller must keep this lock through the final daily-count check, broker
    submission, and durable count increment. Lock contention fails closed.

    Raises:
        DailyOrderLockUnavailable: If the lock cannot be acquired immediately.
    """
    path = broker_dir(broker) / _LOCK_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = path.open("a+b")
    except OSError as exc:
        raise DailyOrderLockUnavailable(
            f"the {broker} order-submission lock is unavailable"
        ) from exc
    try:
        _try_lock(handle)
    except OSError as exc:
        handle.close()
        raise DailyOrderLockUnavailable(
            f"another {broker} order submission is already in progress"
        ) from exc
    try:
        yield
    finally:
        try:
            _unlock(handle)
        finally:
            handle.close()


def read_daily_count(broker: str) -> int:
    """Read the number of orders counted today.

    Args:
        broker: Broker key.

    Returns:
        The current UTC day's count, zero on the first day or after rollover.

    Raises:
        DailyCountError: The stored counter cannot be trusted.
    """
    return _read_counter(broker, _utc_today())[1]


def increment_daily_count(broker: str, action_id: str | None = None) -> int:
    """Persist ``broker``'s incremented count for today (atomic). Returns new count."""
    today = _utc_today()
    if action_id is not None and not (1 <= len(action_id) <= 128):
        raise DailyCountError("action_id must contain 1-128 characters")
    counter_date, count, action_ids = _read_counter(broker, today)
    if action_id is not None and action_id in action_ids:
        return count
    if counter_date != today:
        action_ids = []
    count += 1
    if action_id is not None:
        action_ids.append(action_id)
    _write_counter(broker, today, count, action_ids)
    return count


def reserve_daily_slot(broker: str, limit: int) -> str:
    """Persist a permit under the caller's daily order lock before dispatch.

    Args:
        broker: Broker key.
        limit: Authorized UTC daily count.

    Returns:
        Unique permit identifier for releasing a confirmed refusal.

    Raises:
        DailyCountError: The permit cannot be safely reserved.
    """
    today = _utc_today()
    date, count, ids = _read_counter(broker, today)
    if count >= limit:
        raise DailyCountError("daily order limit reached")
    slot = f"slot-{uuid.uuid4().hex}"
    _write_counter(broker, today, count + 1, [*ids, slot] if date == today else [slot])
    return slot


def release_daily_slot(broker: str, slot: str) -> None:
    """Release only this attempt's permit while still holding the broker lock.

    Args:
        broker: Broker key.
        slot: Permit for a known refusal or an order never dispatched.

    Raises:
        DailyCountError: The release could not be confirmed.
    """
    today = _utc_today()
    date, count, ids = _read_counter(broker, today)
    if date != today:
        return
    if slot not in ids:
        raise DailyCountError("missing daily order permit")
    ids.remove(slot)
    if count == 1:
        try:
            _counter_path(broker).unlink()
        except OSError as exc:
            raise DailyCountError("could not release daily order permit") from exc
    else:
        _write_counter(broker, today, count - 1, ids)


def _write_counter(broker: str, today: str, count: int, action_ids: list[str]) -> None:
    path = _counter_path(broker)
    tmp = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    payload = json.dumps({"date": today, "count": count, "action_ids": action_ids}, ensure_ascii=False)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tmp.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(payload + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    except Exception as exc:
        try:
            tmp.unlink()
        except OSError as cleanup_exc:
            exc.add_note(f"temporary count cleanup also failed: {cleanup_exc}")
        raise DailyCountError("daily order count could not be persisted") from exc


def _read_counter(broker: str, today: str) -> tuple[str | None, int, list[str]]:
    path = _counter_path(broker)
    try:
        raw = decode_state(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, 0, []
    except (OSError, ValueError) as exc:
        raise DailyCountError("daily order count cannot be read") from exc
    if not isinstance(raw, dict):
        raise DailyCountError("daily order count has an invalid schema")
    date, count, values = raw.get("date"), raw.get("count"), raw.get("action_ids", [])
    try:
        valid_date = (
            isinstance(date, str)
            and calendar_date.fromisoformat(date).isoformat() == date
        )
    except ValueError:
        valid_date = False
    if (
        not valid_date
        or isinstance(count, bool) or not isinstance(count, int) or count < 0
        or not isinstance(values, list)
        or any(
            not isinstance(value, str) or not (1 <= len(value) <= 128)
            for value in values
        )
        or len(set(values)) != len(values)
        or len(values) > count
    ):
        raise DailyCountError("daily order count has an invalid schema")
    if date > today:
        raise DailyCountError("daily order count date is in the future")
    # Keep previous action IDs until the first new write for recovery deduplication.
    return date, count if date == today else 0, values
