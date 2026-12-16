"""Bounded, read-only continuations for one observed broker response."""

from collections import OrderedDict
from datetime import datetime, timezone
from hashlib import sha256
import json
import secrets
from threading import Lock
import time

from src.config.limits import TOOL_RESULT_LIMIT
from src.providers.session_context import current_llm_session_id
from src.tools.redaction import redact_tool_result
from src.trading import connections
from src.trading.profiles import profile_by_id
from src.trading.verification import _verification_scope

PAGE_PARAMETER = {
    "type": "string",
    "description": "Repeat the same read with next_page_cursor as page_cursor for more rows from that observation. Omit for fresh data.",
}
_TTL = 300
_MAX_BYTES = 16 * 1024 * 1024
_lock = Lock()
_books = OrderedDict()
_RESTART = "Page unavailable or connection changed. Restart without page_cursor and discard earlier pages."


def _scope(operation, profile_id, options):
    identifier = options.get("connection_id")
    connection = connections.ConnectionStore().get(identifier) if identifier else None
    profile = profile_by_id(profile_id or (connection.profile_id if connection else None))
    if profile.transport == "local_plugin" and not connection:
        candidates = [row for row in connections.ConnectionStore().list() if row.profile_id == profile.id]
        if len(candidates) != 1:
            raise ValueError("Choose one saved connection_id for this plugin.")
        connection = candidates[0]
    if connection and connection.credentials_pending:
        raise ValueError("Credential update incomplete. Save credentials again and retry.")
    if connection and connection.profile_id != profile.id:
        raise ValueError("Select the profile belonging to this connection.")
    identity = [operation, profile.id, options, current_llm_session_id(), str(_verification_scope(profile.id)),
                connection.binding_key if connection else None]
    return profile.id, sha256(json.dumps(identity, sort_keys=True).encode()).digest()


def _expire():
    now = time.monotonic()
    while _books and next(iter(_books.values()))[0] <= now:
        _books.popitem(last=False)


def _pages(payload, operation, identifier, scope):
    # Remote MCP replies duplicate their normalized records as text and wire JSON.
    if payload.get("transport") == "remote_mcp":
        for key in ("data", "structured_content", "content", "text"):
            payload.pop(key, None)
    keys = ("positions", "holdings", "net_positions") if operation == "positions" else (
        "open_orders", "orders", "executions", "history",
    )
    books = {k: payload.pop(k) for k in keys if isinstance(payload.get(k), list)}
    if not books or payload.get("mapping_error"):
        raise ValueError("No mapped records to page. Check the connector CLI.")
    totals = {k: len(v) for k, v in books.items()}
    length = max(totals.values())
    observed = datetime.now(timezone.utc).isoformat()
    token = secrets.token_hex(24)
    pages = []
    start = 0
    size = 0
    while True:
        low, high = min(length, start + 1), min(length, start + 100)
        best = None
        while low <= high:
            stop = (low + high) // 2
            info = dict(observed_at=observed, totals=totals, connection_id=identifier,
                        offsets={k: min(start, total) for k, total in totals.items()}, more=stop < length)
            page = dict(payload, page=info, **{k: rows[start:stop] for k, rows in books.items()})
            if stop < length:
                page.pop("next_page_path", None)
                if "executions_complete" in page:
                    page["executions_complete"] = False
                page["next_page_cursor"] = f"{token}:{len(pages)+1}"
            encoded = json.dumps(page, ensure_ascii=False).encode()
            if len(encoded) <= TOOL_RESULT_LIMIT:
                best = stop, encoded
                low = stop + 1
            else:
                high = stop - 1
        if best is None:
            raise ValueError("A single broker record exceeds the Agent limit. Use the connector CLI.")
        start, encoded = best
        size += len(encoded)
        if size > _MAX_BYTES:
            raise ValueError("Broker response too large. Narrow the request or use the connector CLI.")
        pages.append(encoded)
        if start == length:
            break
    if len(pages) > 1:
        with _lock:
            _expire()
            while _books and sum(book[2] for book in _books.values()) + size > _MAX_BYTES:
                _books.popitem(last=False)
            _books[token] = (time.monotonic() + _TTL, scope, size, pages)
    return pages[0].decode()


def read_page(reader, operation, profile_id, options, cursor):
    """Read once or continue an existing response without contacting the broker.

    Args:
        reader: Account-scoped position or order reader.
        operation: Positions or orders.
        profile_id: Caller-selected profile or None for the default.
        options: Normalized overrides and broker filters.
        cursor: Opaque continuation of the same request.

    Returns:
        Complete small response or one bounded JSON page.

    Raises:
        ValueError: Invalid continuation, changed binding or unsupported response.
    """
    profile, scope = _scope(operation, profile_id, options)
    if cursor is not None:
        token, _, index = cursor.partition(":") if isinstance(cursor, str) else ("", "", "")
        with _lock:
            _expire()
            book = _books.get(token)
            if (book is None or book[1] != scope or not index.isascii() or not index.isdigit()
                    or len(index) > 8 or not 0 < int(index) < len(book[3])):
                raise ValueError(_RESTART)
            return book[3][int(index)].decode()
    robinhood = profile_by_id(profile).connector == "robinhood"
    if robinhood and operation == "orders" and options.get("include_executions"):
        raise ValueError("Robinhood returns broker order records only. Omit include_executions.")
    payload = reader(profile, **options)
    if _scope(operation, profile_id, options)[1] != scope:
        raise ValueError(_RESTART)
    if robinhood:
        from src.trading.connectors.robinhood.mcp import direct_read

        payload = direct_read(payload, operation)
    raw = json.dumps(payload, ensure_ascii=False)
    safe = redact_tool_result(raw)
    if max(len(raw), len(safe)) <= TOOL_RESULT_LIMIT:
        return safe if robinhood else raw
    if payload.get("status") != "ok" or payload.get("profile_id") != profile:
        raise ValueError("Broker read failed. Check the connection and retry.")
    return _pages(json.loads(safe), operation, options.get("connection_id"), scope)
